"""Producer: pull public data for the NSE universe into data/. One job at a time (dashboard/jobs.py).

Operations (each is a card on the dashboard's Data-refresh page, with its own progress + log):
  prices    Yahoo OHLCV for the whole universe (~2 min)                     manual: --mode daily
  universe  NSE symbol list (Angel One ∩ Upstox)                            auto inside daily
  events    corporate events (NSE feed + Yahoo splits) -> screener re-scrape of ONLY the
            symbols with a new listing / split / bonus / demerger / results    auto inside daily
  scrape    FULL screener.in re-scrape (sector, shares, EPS, earnings) ~45 min  manual only
  earnings  quarterly/annual Sales, Net Profit, EPS (same screener page)    comes with every scrape

Modes:
  daily               universe -> prices -> events -> event re-scrape -> build snapshot
  recover             re-pull prices ONLY for symbols missing from the snapshot
  universe            refresh the symbol list only
  recover-events      re-run the events check now (e.g. NSE was down) + re-scrape what's due
  scrape              full screener re-scrape of every symbol -> retag
  recover-sector      re-scrape ONLY symbols screener is missing / incomplete / failed for -> retag
  recover-financials  re-scrape ONLY symbols with no earnings history yet -> retag
  retag               re-apply screener classification to the snapshot (no network)

  --limit N           first N symbols (dev / smoke test), any mode
  --force             daily: pull even if the market didn't trade today

Writes data/run_report.json (last run) and data/ops_state.json (per-operation last status + log).
Yahoo .info is no longer pulled: shares/EPS come from screener and refresh on events.
"""
import argparse
import json
import time
from datetime import datetime, timezone

import pandas as pd

import config
from pipeline import fetch, build, universe, screener_sectors, events, ops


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


SCRAPE_PACE = 1.0   # s between screener requests — measured 2026-11-12: ~1 req/s is screener's
                    # sustained per-IP limit (1.45/s 429'd after 94 pages); parallel workers 429 sooner


def _retag_snapshot():
    df = build.retag(pd.read_parquet(config.SNAPSHOT))
    df.to_parquet(config.SNAPSHOT, index=False)
    return df


def _coverage(df):
    num = lambda c: int(pd.to_numeric(df.get(c), errors="coerce").notna().sum())
    fin = screener_sectors.load_financials()
    have_fin = set(fin["symbol"]) if not fin.empty else set()
    return {"pe": num("pe_ratio"), "mcap": num("market_cap_cr"),
            "sector": int((df["sector"] != "Unknown").sum()) if "sector" in df.columns else 0,
            "earnings": int(df["symbol"].isin(have_fin).sum()), "n": len(df)}


def _scrape_op(syms, kind, force=True):
    """Run a screener re-scrape for `syms`, record both the 'scrape' and 'earnings' cards."""
    ops.begin("scrape")
    if not syms:
        ops.end("scrape", "ok", f"{kind}: nothing to re-scrape.", fetched=0, failed=[])
        return {"fetched": 0, "failed": []}
    s = screener_sectors.refresh(syms, pace=SCRAPE_PACE, force=force,
                                 stage=f"screener.in re-scrape ({kind})")
    failed = s.get("failed", [])
    ops.end("scrape", "partial" if failed else "ok",
            f"{kind}: re-scraped {s['fetched']} symbol(s), {len(failed)} failed"
            + (f" ({', '.join(failed[:10])}{' …' if len(failed) > 10 else ''})" if failed else "")
            + ".", fetched=s["fetched"], failed=failed)
    return s


def _earnings_op(df, fetched):
    ops.begin("earnings")
    c = _coverage(df)
    have = set(screener_sectors.load_financials()["symbol"])   # read once, not once per symbol
    missing = [s for s in df["symbol"] if s not in have]
    ops.end("earnings", "ok" if not missing else "partial",
            f"Earnings history for {c['earnings']}/{c['n']} symbols "
            f"({fetched} updated this run).", missing=missing[:400], n_missing=len(missing))


def _events_op(syms, yahoo_splits):
    """Check corporate events -> re-scrape only what's due. Returns (due, info)."""
    ops.begin("events")
    events.stage(0, 1)
    rows = screener_sectors._load_existing()
    due, info = events.due_for_rescrape(syms, rows, yahoo_splits)
    events.stage(1, 1)
    by = {}
    for why in (w.split(" ")[0] for ws in due.values() for w in ws):
        by[why] = by.get(why, 0) + 1
    note = "" if info["nse_ok"] else (f" NSE feed unreachable ({info['nse_error']}) — used Yahoo "
                                      "splits + new + stale only; press Retry to re-check NSE.")
    ops.end("events", "ok" if info["nse_ok"] else "partial",
            f"{len(due)} symbol(s) due for re-scrape "
            f"({', '.join(f'{k} {v}' for k, v in sorted(by.items())) or 'no events'}).{note}",
            due={s: w for s, w in sorted(due.items())}, **info)
    return due, info


def main(mode="daily", limit=None, force=False):
    t0 = time.time()
    done = lambda: print(f"=== done in {(time.time()-t0)/60:.1f} min ===", flush=True)

    if mode == "universe":
        ops.begin("universe")
        u = universe.refresh_universe()
        ops.end("universe", "ok" if u.get("written") or "unchanged" in u["note"] else "partial",
                u["note"], total=u.get("total"), added=u.get("added", [])[:50],
                removed=u.get("removed", [])[:50])
        return done()

    if mode == "retag":
        if not config.SNAPSHOT.exists():
            print("[retag] no snapshot to retag — run a daily first", flush=True); return
        df = _retag_snapshot()
        _write_report(df, df["symbol"].tolist(), mode, time.time() - t0,
                      {"summary": f"Re-tagged from the local screener map ({len(df)} rows)."})
        return done()

    if mode in ("scrape", "recover-sector", "recover-financials", "recover-events"):
        if not config.SNAPSHOT.exists():
            print(f"[{mode}] no snapshot — run a daily first", flush=True); return
        syms = _universe(limit)
        if mode == "scrape":
            todo, kind = syms, "full"
        elif mode == "recover-sector":
            rows = screener_sectors._load_existing()
            prev_failed = set((ops.load().get("scrape") or {}).get("failed", []))
            todo = [s for s in syms if s not in rows or s in prev_failed
                    or not str(rows[s].get("scr_market_cap_cr", "")).strip()
                    or not str(rows[s].get("sector", "")).strip()]
            kind = "retry missing/failed"
        elif mode == "recover-financials":
            have = set(screener_sectors.load_financials()["symbol"])
            todo, kind = [s for s in syms if s not in have], "retry missing earnings"
        else:
            due, _ = _events_op(syms, {})
            todo, kind = list(due), "events"
        s = _scrape_op(todo, kind)
        df = _retag_snapshot()
        _earnings_op(df, s["fetched"])
        c = _coverage(df)
        _write_report(df, syms, mode, time.time() - t0, {
            "refetched": s["fetched"],
            "summary": (f"Screener re-scrape ({kind}): {s['fetched']} fetched, "
                        f"{len(s['failed'])} failed. Now P/E {c['pe']}/{c['n']}, market cap "
                        f"{c['mcap']}/{c['n']}, sector {c['sector']}/{c['n']}, earnings "
                        f"{c['earnings']}/{c['n']}.")})
        return done()

    # ---------------- daily / recover: prices ----------------
    uni_info = None
    if mode == "daily":
        ops.begin("universe")
        uni_info = universe.refresh_universe()
        ops.end("universe", "ok" if (uni_info.get("written") or uni_info.get("total")) else "partial",
                uni_info["note"], total=uni_info.get("total"),
                added=uni_info.get("added", [])[:50], removed=uni_info.get("removed", [])[:50])
    syms = _universe(limit)
    print(f"=== run_daily [{mode}]: {len(syms)} universe symbols ===", flush=True)

    ops.begin("prices")
    if mode == "daily" and config.SNAPSHOT.exists() and not force:
        traded, last = _market_traded_today()
        if not traded:
            existing = pd.read_parquet(config.SNAPSHOT)
            day = pd.Timestamp.now(tz="Asia/Kolkata").strftime("%A")
            msg = (f"Market closed today ({day}) — no new NSE session; kept the last trading "
                   f"day ({last or 'last session'}).")
            ops.end("prices", "skipped", msg)
            _events_op(syms, {})       # events still worth checking (results get declared any day)
            _write_report(existing, syms, mode, time.time() - t0,
                          {"market_closed": True, "last_session": last, "summary": msg})
            return done()

    if mode == "recover":
        if not config.SNAPSHOT.exists():
            print("[recover] no snapshot — running a full daily instead", flush=True)
            return main("daily", limit)
        existing = pd.read_parquet(config.SNAPSHOT)
        missing = [s for s in syms if s not in set(existing["symbol"])]
        hist = fetch.history(missing) if missing else {}
        fund = fetch.cached_fundamentals(list(hist)) if hist else None   # no network
        df = build.build_recovered(existing, hist, fund) if hist else existing
        df.to_parquet(config.SNAPSHOT, index=False)
        still = [s for s in missing if s not in hist]
        ops.end("prices", "partial" if still else "ok",
                f"Retry missing: recovered {len(hist)} of {len(missing)} missing symbols.",
                missing=still[:400], n_missing=len(still))
        _write_report(df, syms, mode, time.time() - t0,
                      {"recovered": len(hist), "missing_before": len(missing),
                       "summary": f"Retry-missing prices: {len(hist)}/{len(missing)} recovered."})
        return done()

    hist = fetch.history(syms)
    fund = fetch.cached_fundamentals(list(hist))   # no network; old Yahoo shares = fallback only
    still = [s for s in syms if s not in hist]
    ops.end("prices", "partial" if still else "ok",
            f"OHLCV for {len(hist)}/{len(syms)} symbols"
            + (f"; {len(still)} missing (press Retry)." if still else "."),
            missing=still[:400], n_missing=len(still))

    # ---------------- events -> targeted screener re-scrape ----------------
    due, _ = _events_op(list(hist), dict(fetch.LAST_SPLITS))
    s = _scrape_op(list(due), "events")

    df = build.build_and_save(hist, fund)
    _earnings_op(df, s["fetched"])
    c = _coverage(df)
    summ = (f"Daily: OHLCV {len(hist)}/{len(syms)} · events re-scraped {s['fetched']} "
            f"({len(s['failed'])} failed) · P/E {c['pe']} · market cap {c['mcap']} · "
            f"earnings {c['earnings']}.")
    extra = {"summary": summ, "events_due": len(due)}
    if uni_info and uni_info.get("written"):
        extra["universe_delta"] = {"total": uni_info["total"], "n_added": len(uni_info["added"]),
                                   "n_removed": len(uni_info["removed"]),
                                   "added": uni_info["added"][:50]}
    _write_report(df, syms, mode, time.time() - t0, extra)
    done()


MODES = ["daily", "recover", "universe", "recover-events", "scrape", "recover-sector",
         "recover-financials", "retag"]


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=MODES, default="daily")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--force", action="store_true",
                    help="daily: bypass the market-closed guard and pull even on weekends/holidays")
    a = ap.parse_args()
    main(a.mode, a.limit, force=a.force)
