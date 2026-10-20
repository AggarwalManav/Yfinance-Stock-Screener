"""Daily producer: pull Yahoo data for the NSE universe and write daily_snapshot.parquet.

Modes (matches the dashboard's Data-refresh tab):
  python run_daily.py --mode daily         # OHLCV pull for the whole universe (fundamentals
                                           #   reused from cache within TTL) -> rebuild snapshot
  python run_daily.py --mode recover       # re-pull ONLY the symbols missing from the last
                                           #   snapshot, splice them in, recompute ranks
  python run_daily.py --mode fundamentals  # force a full fundamentals re-pull (ignore TTL)
  python run_daily.py --mode scrape        # FULL screener.in re-scrape (sector + implied EPS/
                                           #   shares) -> retag snapshot; the monthly EPS refresh
  python run_daily.py --mode recover-sector # re-scrape ONLY symbols screener is missing/incomplete
                                           #   for -> retag (the dashboard's retry-missing button)

  python run_daily.py --limit 200          # first N symbols (dev / smoke test), any mode

Every run writes data/run_report.json (counts + missing symbols) so the dashboard can show
how much of the universe came through. Runs anywhere with internet (no India IP) — the point.
"""
import argparse
import json
import time
from datetime import datetime, timezone

import pandas as pd

import config
from pipeline import fetch, build, universe, screener_sectors


def _scrape_missing_sectors(syms):
    """Scrape screener.in for ONLY the symbols not yet in the committed classification map
    (new listings). On a normal day that's zero; an IPO day is a handful — seconds. Best-effort:
    screener being unreachable from the runner just leaves those symbols 'Unknown' until next
    run, never fails the pull. Returns (n_scraped, n_classified)."""
    try:
        have = set(screener_sectors._load_existing())
        missing = [s for s in syms if s not in have]
        if not missing:
            print("[sectors] all symbols already classified — nothing to scrape", flush=True)
            return 0, 0
        print(f"[sectors] scraping {len(missing)} new/missing symbol(s) from screener.in", flush=True)
        summary = screener_sectors.refresh(missing)
        return summary.get("fetched", 0), summary.get("classified", 0)
    except Exception as e:
        print(f"[sectors] scrape skipped ({type(e).__name__}: {str(e)[:60]})", flush=True)
        return 0, 0


def _write_report(df, universe_syms, mode, duration_s, extra=None):
    """Persist a small JSON tally of this run for the dashboard's Data-refresh tab.
    `extra` carries mode-specific counts + a human-readable `summary` sentence."""
    present = set(df["symbol"]) if not df.empty else set()
    missing = sorted(set(universe_syms) - present)
    mc = pd.to_numeric(df.get("market_cap_cr"), errors="coerce") if not df.empty else pd.Series(dtype=float)
    report = {
        "mode": mode,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "duration_min": round(duration_s / 60, 1),
        # dominant (modal) session, not max: a handful of symbols can carry a stray later
        # bar (e.g. a holiday tick) that would otherwise misreport the whole snapshot's vintage.
        "asof": (str(df["asof"].value_counts().idxmax())
                 if "asof" in df.columns and not df.empty else None),
        "universe": len(universe_syms),
        "rows": int(len(df)),
        "history_retrieved": len(present),
        "history_missing": len(missing),
        "market_cap_present": int(mc.notna().sum()),
        "sector_present": int((df["sector"] != "Unknown").sum()) if "sector" in df.columns else 0,
        "full_history": int(df["full_history"].sum()) if "full_history" in df.columns else 0,
        "cap_tiers": (df["cap_tag"].value_counts().to_dict() if "cap_tag" in df.columns else {}),
        "missing_symbols": missing,
    }
    if extra:
        report.update(extra)
    config.RUN_REPORT.write_text(json.dumps(report, indent=2))
    print(f"[report] {report.get('summary', '')}".rstrip(), flush=True)
    print(f"[report] {report['history_retrieved']}/{report['universe']} symbols · "
          f"mcap {report['market_cap_present']} · sector {report['sector_present']} · "
          f"{report['history_missing']} missing -> {config.RUN_REPORT.name}", flush=True)
    return report


def _universe(limit=None):
    syms = pd.read_csv(config.UNIVERSE_CSV)["symbol"].dropna().astype(str).tolist()
    return syms[:limit] if limit else syms


def _market_traded_today(probe="RELIANCE"):
    """Cheap market-open probe: pull one liquid symbol and compare its latest bar date to
    today (IST). If the latest bar isn't today, NSE didn't trade today — a weekend, an
    exchange holiday, or pre-open — so a full universe pull would only re-fetch the last
    session's data we already hold. Returns (traded_today: bool, last_bar_date_iso | None).
    On any uncertainty (probe failed / no data), returns (True, None) so we never *wrongly*
    skip a real trading day — we'd rather do a redundant pull than miss a live one."""
    try:
        df = fetch.history([probe], period="5d").get(probe)
        if df is None or df.empty:
            return True, None                       # uncertain -> proceed
        last = pd.Timestamp(df.index[-1]).date()
        today = pd.Timestamp.now(tz="Asia/Kolkata").date()
        return (last >= today), last.isoformat()
    except Exception:
        return True, None                           # uncertain -> proceed


def main(mode="daily", limit=None, force=False):
    t0 = time.time()
    uni_info = None

    if mode == "retag":
        # Re-apply sector/industry classification from the committed screener.in map. No Yahoo
        # pull — classification is static and price-independent, so this works any day.
        if not config.SNAPSHOT.exists():
            print("[retag] no snapshot to retag — run a daily first", flush=True)
            return
        df = build.retag(pd.read_parquet(config.SNAPSHOT))
        df.to_parquet(config.SNAPSHOT, index=False)
        scr_n = int((df.get("scr_sector", pd.Series(dtype=str)).astype(str).str.len() > 0).sum())
        extra = {"added_type": "classification",
                 "summary": (f"Re-tagged sector/industry from screener.in — {scr_n}/{len(df)} "
                             f"symbols now carry a screener classification.")}
        print(f"[retag] {extra['summary']}", flush=True)
        _write_report(df, df["symbol"].tolist(), mode, time.time() - t0, extra)
        print(f"=== done in {(time.time()-t0)/60:.1f} min ===", flush=True)
        return

    if mode in ("scrape", "recover-sector"):
        # Screener.in re-scrape — the source of the sector/industry map, the implied share count
        # (market-cap fallback) AND the implied EPS (P/E). Price-independent, so it just rewrites
        # screener_sectors.csv then RETAGS the existing snapshot in place (no Yahoo pull) so P/E +
        # screener market cap pick up the fresh numbers.
        #   scrape          = FULL --force re-fetch of every symbol (the monthly EPS/shares refresh;
        #                     EPS moves each earnings season, so the stored value must be re-pulled).
        #   recover-sector  = retry-missing — re-fetch only symbols screener is missing/incomplete
        #                     for (refresh()'s own todo logic: unseen OR no market cap OR no P/E col).
        if not config.SNAPSHOT.exists():
            print(f"[{mode}] no snapshot to retag — run a daily first", flush=True)
            return
        syms = _universe(limit)
        full = (mode == "scrape")
        summary = screener_sectors.refresh(syms, force=full)
        df = build.retag(pd.read_parquet(config.SNAPSHOT))
        df.to_parquet(config.SNAPSHOT, index=False)
        pe_n = int(pd.to_numeric(df.get("pe_ratio"), errors="coerce").notna().sum())
        mc_n = int(pd.to_numeric(df.get("market_cap_cr"), errors="coerce").notna().sum())
        sec_n = int((df["sector"] != "Unknown").sum()) if "sector" in df.columns else 0
        kind = "Full monthly" if full else "Retry-missing"
        extra = {"added_type": "sector", "refetched": summary.get("fetched", 0),
                 "summary": (f"{kind} screener re-scrape — re-fetched {summary.get('fetched', 0)} "
                             f"symbol(s) ({summary.get('err', 0)} err). Now: sector {sec_n}/{len(df)}, "
                             f"P/E {pe_n}/{len(df)}, market cap {mc_n}/{len(df)}.")}
        print(f"[{mode}] {extra['summary']}", flush=True)
        _write_report(df, syms, mode, time.time() - t0, extra)
        print(f"=== done in {(time.time()-t0)/60:.1f} min ===", flush=True)
        return

    if mode == "daily":
        # keep the universe current (IPOs in / delistings out) before pulling — best-effort.
        uni_info = universe.refresh_universe()
        print(f"[universe] {uni_info['note']}", flush=True)
    syms = _universe(limit)
    print(f"=== run_daily [{mode}]: {len(syms)} universe symbols ===", flush=True)

    # Market-closed guard (daily only): on weekends / NSE holidays / pre-open, Yahoo just
    # returns the last session's bars. Don't re-pull the whole universe for data we already
    # have — report "market closed" and leave the existing snapshot untouched.
    if mode == "daily" and config.SNAPSHOT.exists() and not force:
        traded, last = _market_traded_today()
        if not traded:
            existing = pd.read_parquet(config.SNAPSHOT)
            day = pd.Timestamp.now(tz="Asia/Kolkata").strftime("%A")
            extra = {"added_type": "none", "market_closed": True,
                     "last_session": last,
                     "summary": (f"Market closed today ({day}) — no new NSE session. "
                                 f"Showing the last trading day ({last or 'last session'}); "
                                 f"snapshot unchanged.")}
            print(f"[daily] market closed today ({day}); last session {last} — "
                  f"skipping full pull, keeping existing snapshot", flush=True)
            _write_report(existing, syms, mode, time.time() - t0, extra)
            print(f"=== done in {(time.time()-t0)/60:.1f} min ===", flush=True)
            return

    if mode == "recover-fund":
        # Retry-missing for FUNDAMENTALS: the Saturday .info pull is flaky, so some symbols land
        # with no shares/market cap (they still have price/history rows). Re-pull Yahoo .info for
        # ONLY those, forcing ttl_days=0 so the cache (which stamps even an empty result 'fresh'
        # for 7 days) doesn't re-skip them, then recompute market cap from the existing price.
        if not config.SNAPSHOT.exists():
            print("[recover-fund] no snapshot — run a daily first", flush=True)
            return
        existing = pd.read_parquet(config.SNAPSHOT)
        mc = pd.to_numeric(existing.get("market_cap_cr"), errors="coerce")
        sh = pd.to_numeric(existing.get("shares_used"), errors="coerce")
        need = [s for s in existing.loc[mc.isna() | sh.isna(), "symbol"].astype(str)
                if s in set(syms)]
        print(f"[recover-fund] {len(need)} symbols missing shares/market cap", flush=True)
        if not need:
            df = existing
            extra = {"added_type": "fundamentals", "recovered": 0, "missing_before": 0,
                     "summary": "Retry-missing fundamentals: 0 symbols were missing shares/market cap."}
        else:
            fund = fetch.fundamentals(need, ttl_days=0)       # force a fresh .info pull, bypass TTL
            df = build.build_fund_recovered(existing, fund)
            df.to_parquet(config.SNAPSHOT, index=False)
            got = int(pd.to_numeric(df.loc[df["symbol"].isin(need), "market_cap_cr"],
                                    errors="coerce").notna().sum())
            mc_total = int(pd.to_numeric(df["market_cap_cr"], errors="coerce").notna().sum())
            print(f"[recover-fund] recovered market cap for {got}/{len(need)}", flush=True)
            extra = {"added_type": "fundamentals", "recovered": got, "missing_before": len(need),
                     "summary": (f"Retry-missing fundamentals: re-pulled {len(need)} symbols from "
                                 f"Yahoo, recovered shares/market cap for {got}; market cap now "
                                 f"{mc_total}/{len(df)}.")}
        _write_report(df, syms, mode, time.time() - t0, extra)
        print(f"=== done in {(time.time()-t0)/60:.1f} min ===", flush=True)
        return

    if mode == "recover":
        # Re-pull ONLY what the last snapshot is missing; splice into it and recompute ranks.
        if not config.SNAPSHOT.exists():
            print("[recover] no existing snapshot — falling back to a full daily run", flush=True)
            return main("daily", limit)
        existing = pd.read_parquet(config.SNAPSHOT)
        missing = [s for s in syms if s not in set(existing["symbol"])]
        print(f"[recover] {len(missing)} symbols missing from last snapshot", flush=True)
        if not missing:
            df = existing
            extra = {"added_type": "OHLCV", "recovered": 0, "missing_before": 0,
                     "summary": "Retry-missing: 0 symbols were missing — nothing to add."}
        else:
            hist_new = fetch.history(missing)
            print(f"[recover] recovered OHLCV for {len(hist_new)}/{len(missing)} of the missing")
            fund = fetch.fundamentals(list(hist_new.keys()))   # cache-first
            df = build.build_recovered(existing, hist_new, fund)
            df.to_parquet(config.SNAPSHOT, index=False)
            print(f"[recover] snapshot now {len(df)} rows", flush=True)
            extra = {"added_type": "OHLCV", "recovered": len(hist_new),
                     "missing_before": len(missing),
                     "summary": (f"Retry-missing: added OHLCV for {len(hist_new)} of "
                                 f"{len(missing)} missing symbols; snapshot now {len(df)} rows.")}
    else:
        # daily  : OHLCV pull + scrape sectors for new listings + TTL-cached shares
        # fundamentals (Saturday job): force a full shares/market-cap re-pull for EVERY symbol
        hist = fetch.history(syms)
        print(f"[hist] got OHLCV for {len(hist)}/{len(syms)} symbols")
        sec_scraped = sec_class = 0
        if mode == "daily":
            # scrape only the symbols screener hasn't classified yet (new listings)
            sec_scraped, sec_class = _scrape_missing_sectors(list(hist.keys()))
        fund = fetch.fundamentals(list(hist.keys()), ttl_days=0 if mode == "fundamentals" else None)
        df = build.build_and_save(hist, fund)
        mc_n = int(pd.to_numeric(df.get("market_cap_cr"), errors="coerce").notna().sum())
        sec_n = int((df["sector"] != "Unknown").sum())
        if mode == "fundamentals":
            extra = {"added_type": "fundamentals", "refetched": len(fund),
                     "summary": (f"Weekly (Saturday) shares/market-cap refresh — re-pulled all "
                                 f"{len(fund)} symbols (market cap {mc_n}, sector {sec_n}).")}
        else:
            s = (f"Daily: OHLCV for {len(hist)}/{len(syms)} · market cap {mc_n} · "
                 f"sector {sec_n} · full 52w-history {int(df['full_history'].sum())}.")
            if sec_scraped:
                s += f" Scraped {sec_scraped} new symbol(s) for sector ({sec_class} classified)."
            extra = {"added_type": "OHLCV"}
            if uni_info and uni_info.get("written"):
                extra["universe_delta"] = {"total": uni_info["total"],
                                           "n_added": len(uni_info["added"]),
                                           "n_removed": len(uni_info["removed"]),
                                           "added": uni_info["added"][:50]}
                s += (f" Universe refreshed: +{len(uni_info['added'])} new / "
                      f"-{len(uni_info['removed'])} delisted (now {uni_info['total']}).")
            extra["summary"] = s

    _write_report(df, syms, mode, time.time() - t0, extra)
    print(f"=== done in {(time.time()-t0)/60:.1f} min ===", flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode",
                    choices=["daily", "recover", "recover-fund", "fundamentals", "retag",
                             "scrape", "recover-sector"],
                    default="daily")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--refresh-fund", action="store_true",
                    help="alias for --mode fundamentals (back-compat)")
    ap.add_argument("--force", action="store_true",
                    help="daily: bypass the market-closed guard and pull even on weekends/"
                         "holidays (e.g. to regenerate the snapshot after a schema change)")
    a = ap.parse_args()
    main("fundamentals" if a.refresh_fund else a.mode, a.limit, force=a.force)
