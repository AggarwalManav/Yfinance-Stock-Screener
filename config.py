"""Paths + tunables for the yfinance-based NSE screener producer.

Design goal: produce a data/daily_snapshot.parquet that is COLUMN-COMPATIBLE with the
existing dashboard (github.com/AggarwalManav/NSE-Screener) so that dashboard runs
unchanged — but sourced entirely from Yahoo Finance (yfinance), which is reachable from
any cloud IP. No NSE/Screener scraping, no India-IP dependency.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
DATA.mkdir(parents=True, exist_ok=True)

UNIVERSE_CSV = DATA / "universe.csv"          # seed NSE symbol list (committed)
FUND_CACHE = DATA / "fundamentals_cache.parquet"   # slow-changing .info fields, TTL'd
SNAPSHOT = DATA / "daily_snapshot.parquet"    # the dashboard contract output
CORP_ACTIONS = DATA / "corp_actions.parquet"  # corporate-action ledger (optional; not yet produced)
EVENTS_REPORT = DATA / "events_report.csv"    # this-run events (optional; not yet produced)
RUN_REPORT = DATA / "run_report.json"         # last producer run: counts + missing symbols (committed)
SCREENER_SECTORS = DATA / "screener_sectors.csv"   # static screener.in 4-tier classification (committed)

# --- tunables ---
HISTORY_PERIOD = "1y"          # yfinance history window (52-week metrics + momentum)
HISTORY_BATCH = 50             # tickers per yf.download call (bulk-of-2564 gets rate-limited)
BATCH_SLEEP = 1.5              # seconds between history batches (politeness)
MAX_RETRIES = 4               # retries on YFRateLimitError, exponential backoff
BACKOFF_BASE = 5.0            # first backoff sleep (s); doubles each retry
MIN_FULL_HISTORY_DAYS = 240    # >= this many trading days ⇒ full_history=True
FUND_TTL_DAYS = 7              # re-pull fundamentals (mcap/shares/sector) at most weekly
MOMENTUM_LOOKBACK = 5          # trading days for the up_days_5 momentum read
PEERS_TOP_N = 4               # sector_peers_top size

# SEBI-style market-cap tiers by overall market-cap rank
LARGE_CAP_MAX_RANK = 100       # ranks 1..100  -> large
MID_CAP_MAX_RANK = 250         # ranks 101..250 -> mid ; rest -> small
