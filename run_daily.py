"""Daily producer: pull Yahoo data for the NSE universe and write daily_snapshot.parquet.

Modes (matches the dashboard's Data-refresh tab):
  python run_daily.py --mode daily         # OHLCV pull for the whole universe (fundamentals
                                           #   reused from cache within TTL) -> rebuild snapshot
  python run_daily.py --mode recover       # re-pull ONLY the symbols missing from the last
                                           #   snapshot, splice them in, recompute ranks
  python run_daily.py --mode fundamentals  # force a full fundamentals re-pull (ignore TTL)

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
from pipeline import fetch, build


def _write_report(df, universe_syms, mode, duration_s):
    """Persist a small JSON tally of this run for the dashboard's Data-refresh tab."""
    present = set(df["symbol"]) if not df.empty else set()
    missing = sorted(set(universe_syms) - present)
    mc = pd.to_numeric(df.get("market_cap_cr"), errors="coerce") if not df.empty else pd.Series(dtype=float)
    report = {
        "mode": mode,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "duration_min": round(duration_s / 60, 1),
        "asof": (df["asof"].max() if "asof" in df.columns and not df.empty else None),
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
    config.RUN_REPORT.write_text(json.dumps(report, indent=2))
    print(f"[report] {report['history_retrieved']}/{report['universe']} symbols · "
          f"mcap {report['market_cap_present']} · sector {report['sector_present']} · "
          f"{report['history_missing']} missing -> {config.RUN_REPORT.name}", flush=True)
    return report


def _universe(limit=None):
    syms = pd.read_csv(config.UNIVERSE_CSV)["symbol"].dropna().astype(str).tolist()
    return syms[:limit] if limit else syms


def main(mode="daily", limit=None):
    t0 = time.time()
    syms = _universe(limit)
    print(f"=== run_daily [{mode}]: {len(syms)} universe symbols ===", flush=True)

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
        else:
            hist_new = fetch.history(missing)
            print(f"[recover] recovered OHLCV for {len(hist_new)}/{len(missing)} of the missing")
            fund = fetch.fundamentals(list(hist_new.keys()))   # cache-first
            df = build.build_recovered(existing, hist_new, fund)
            df.to_parquet(config.SNAPSHOT, index=False)
            print(f"[recover] snapshot now {len(df)} rows", flush=True)
    else:
        # daily (OHLCV + cached fundamentals) or fundamentals (force full fundamentals re-pull)
        hist = fetch.history(syms)
        print(f"[hist] got OHLCV for {len(hist)}/{len(syms)} symbols")
        fund = fetch.fundamentals(list(hist.keys()), ttl_days=0 if mode == "fundamentals" else None)
        df = build.build_and_save(hist, fund)

    _write_report(df, syms, mode, time.time() - t0)
    print(f"=== done in {(time.time()-t0)/60:.1f} min ===", flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["daily", "recover", "fundamentals"], default="daily")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--refresh-fund", action="store_true",
                    help="alias for --mode fundamentals (back-compat)")
    a = ap.parse_args()
    main("fundamentals" if a.refresh_fund else a.mode, a.limit)
