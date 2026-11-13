"""Paths + tunables for the NSE screener. Everything runs locally on this computer.

data/  = the LIVE data (snapshot, caches, watchlists). Not tracked by git, so refreshing it
         never conflicts with `git pull`.
seed/  = a starter copy of the data, tracked in git. On first run any file missing from data/
         is copied from seed/, so a fresh clone has a working dashboard immediately.
"""
import shutil
from pathlib import Path

# Verify HTTPS against the OPERATING SYSTEM's certificate store instead of Python's bundled one.
# Antivirus / office networks that inspect HTTPS install their own root certificate in the OS;
# without this, every request on such a laptop fails with a certificate error.
try:
    import truststore
    truststore.inject_into_ssl()
except Exception:
    pass

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
SEED = ROOT / "seed"
DATA.mkdir(parents=True, exist_ok=True)
if SEED.is_dir():
    for _f in SEED.iterdir():
        if _f.is_file() and not (DATA / _f.name).exists():
            shutil.copy2(_f, DATA / _f.name)

UNIVERSE_CSV = DATA / "universe.csv"          # NSE symbol list (self-refreshing)
FUND_CACHE = DATA / "fundamentals_cache.parquet"   # slow-changing .info fields, TTL'd
SNAPSHOT = DATA / "daily_snapshot.parquet"    # the dashboard contract output
CORP_ACTIONS = DATA / "corp_actions.parquet"  # corporate-action ledger (optional; not yet produced)
EVENTS_REPORT = DATA / "events_report.csv"    # this-run events (optional; not yet produced)
OPS_STATE = DATA / "ops_state.json"           # per-operation last status/summary (Data-refresh cards)
RUN_REPORT = DATA / "run_report.json"         # last producer run: counts + missing symbols
FINANCIALS = DATA / "financials.parquet"     # screener quarterly/annual Sales, Net Profit, EPS
SCREENER_SECTORS = DATA / "screener_sectors.csv"   # screener.in classification + implied shares/EPS

# --- tunables ---
HISTORY_PERIOD = "max"         # full available history: all-time high/low + (sliced) 52w + momentum
DAYS_52W = 252                 # trailing trading days treated as the "52-week" window
HISTORY_BATCH = 500            # tickers per yf.download call (measured 2026-11-12: 200-500 w/ threads ≈ 90 s full universe, no 429s)
BATCH_SLEEP = 0.5              # seconds between history batches (politeness)
MAX_RETRIES = 4               # retries on YFRateLimitError, exponential backoff
BACKOFF_BASE = 5.0            # first backoff sleep (s); doubles each retry
MIN_FULL_HISTORY_DAYS = 240    # >= this many trading days ⇒ full_history=True
FUND_TTL_DAYS = 7              # re-pull fundamentals (mcap/shares/sector) at most weekly
MOMENTUM_LOOKBACK = 5          # trading days for the up_days_5 momentum read
PEERS_TOP_N = 4               # rivals shown per leaf (deepest-tier) peer group

# SEBI-style market-cap tiers by overall market-cap rank
LARGE_CAP_MAX_RANK = 100       # ranks 1..100  -> large
MID_CAP_MAX_RANK = 250         # ranks 101..250 -> mid ; rest -> small
