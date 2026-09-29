"""Daily producer: pull Yahoo data for the NSE universe and write daily_snapshot.parquet.

  python run_daily.py                # full universe
  python run_daily.py --limit 200    # first N symbols (dev / smoke test)
  python run_daily.py --refresh-fund # force a fundamentals re-pull (ignore TTL)

Runs anywhere with internet (no India IP needed) — that's the point.
"""
import argparse
import time

import pandas as pd

import config
from pipeline import fetch, build


def main(limit=None, refresh_fund=False):
    t0 = time.time()
    syms = pd.read_csv(config.UNIVERSE_CSV)["symbol"].dropna().astype(str).tolist()
    if limit:
        syms = syms[:limit]
    print(f"=== run_daily: {len(syms)} symbols ===", flush=True)

    hist = fetch.history(syms)
    print(f"[hist] got OHLCV for {len(hist)}/{len(syms)} symbols")

    fund = fetch.fundamentals(list(hist.keys()), ttl_days=0 if refresh_fund else None)

    build.build_and_save(hist, fund)
    print(f"=== done in {(time.time()-t0)/60:.1f} min ===", flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--refresh-fund", action="store_true")
    a = ap.parse_args()
    main(a.limit, a.refresh_fund)
