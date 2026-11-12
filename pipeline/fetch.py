"""Fetch layer — everything from Yahoo Finance via yfinance (cloud-reachable, no
India-IP dependency). Two speeds:

  history()      OHLCV for the whole universe, BATCHED with backoff. A single
                 2564-ticker yf.download gets rate-limited (HTTP 429), so we chunk it.
  fundamentals() per-ticker .info (marketCap / shares / sector / industry) — slower,
                 TTL-cached to disk, refreshed weekly, with rate-limit backoff.
"""
import time
from datetime import datetime, timezone

import pandas as pd
import yfinance as yf
from yfinance.exceptions import YFRateLimitError

import config
from pipeline import progress
import logging
logging.getLogger("yfinance").setLevel(logging.CRITICAL)


def to_yf(symbol: str) -> str:
    """NSE symbol -> Yahoo ticker. Most map by a simple .NS suffix."""
    return f"{symbol.strip().upper()}.NS"


def _chunks(seq, n):
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


LAST_SPLITS = {}   # {symbol: [iso dates]} of Yahoo "Stock Splits" (splits AND bonuses) seen by history()
SPLIT_LOOKBACK_DAYS = 30


def _download_batch(tickers, period, threads=True):
    """One yf.download for a small batch, retrying on rate-limit with exponential
    backoff. threads=False keeps concurrency low so Yahoo doesn't throttle us."""
    delay = config.BACKOFF_BASE
    for attempt in range(config.MAX_RETRIES + 1):
        try:
            return yf.download(tickers, period=period, auto_adjust=True, progress=False,
                               threads=threads, group_by="ticker", actions=True)
        except YFRateLimitError:
            if attempt == config.MAX_RETRIES:
                raise
            print(f"[hist] rate-limited, backoff {delay:.0f}s (attempt {attempt+1})")
            time.sleep(delay)
            delay *= 2
    return None


def _warmup():
    """Establish Yahoo's cookie+crumb with ONE cheap call before the real batches.
    At cold start the crumb fetch can 429 — absorbing it here (with backoff) stops the
    first real batch from going out unauthenticated and losing all its symbols."""
    delay = config.BACKOFF_BASE
    for attempt in range(config.MAX_RETRIES + 1):
        try:
            yf.download(["RELIANCE.NS"], period="1d", auto_adjust=True,
                        progress=False, threads=False)
            print("[hist] session warmed")
            return
        except YFRateLimitError:
            if attempt == config.MAX_RETRIES:
                print("[hist] warmup still rate-limited; continuing anyway")
                return
            time.sleep(delay)
            delay *= 2
        except Exception:
            return   # any non-rate-limit issue: the real batches will surface it


def history(symbols, period=None):
    """Bulk-download adjusted daily OHLCV, one small batch at a time. Returns a dict
    {symbol: DataFrame(open/high/low/close/volume)} keyed by the plain NSE symbol.
    Split/bonus adjusted (auto_adjust=True) so 52-week levels are on today's scale."""
    period = period or config.HISTORY_PERIOD
    out = {}

    LAST_SPLITS.clear()
    cutoff = pd.Timestamp.now() - pd.Timedelta(days=SPLIT_LOOKBACK_DAYS)

    def _run_batches(syms, tag):
        # main pass: threaded big batches (~90 s for the universe). Retry pass: unthreaded small
        # batches — Yahoo silently drops 0-4 random symbols per threaded run; this recovers them.
        bsize = config.HISTORY_BATCH if tag == "main" else 50
        batches = list(_chunks(syms, bsize))
        stage = "Price history" if tag == "main" else "Price history (retrying missing)"
        progress.report(stage, 0, len(syms))
        for bi, batch in enumerate(batches, 1):
            tickers = [to_yf(s) for s in batch]
            try:
                raw = _download_batch(tickers, period, threads=(tag == "main"))
            except YFRateLimitError:
                print(f"[hist:{tag}] batch {bi}/{len(batches)} gave up (rate-limited)")
                raw = None
            if raw is not None and not raw.empty:
                lvl0 = set(raw.columns.get_level_values(0)) if hasattr(raw.columns, "get_level_values") else set()
                for s in batch:
                    yt = to_yf(s)
                    try:
                        df = raw[yt].dropna(how="all") if yt in lvl0 else None
                    except Exception:
                        df = None
                    if df is not None and not df.empty and "Close" in df:
                        df = df.rename(columns=str.lower)
                        out[s] = df[["open", "high", "low", "close", "volume"]].dropna(subset=["close"])
                        if "stock splits" in df:
                            sp = df["stock splits"].fillna(0)
                            idx = sp.index.tz_localize(None) if sp.index.tz is not None else sp.index
                            hits = [d.date().isoformat() for d, v in zip(idx, sp) if v and d >= cutoff]
                            if hits:
                                LAST_SPLITS[s] = hits
            progress.report(stage, min(bi * bsize, len(syms)), len(syms))
            if bi % 5 == 0 or bi == len(batches):
                print(f"[hist:{tag}] batch {bi}/{len(batches)} · {len(out)} symbols so far", flush=True)
            time.sleep(config.BATCH_SLEEP)

    _warmup()                       # establish cookie+crumb so batch 1 isn't lost
    _run_batches(symbols, "main")

    # recovery: retry anything that got no data (cold-start miss or transient drop),
    # now that the session is warm. Delisted/renamed symbols stay missing — that's real.
    missing = [s for s in symbols if s not in out]
    if missing:
        print(f"[hist] recovery pass on {len(missing)} missing symbols", flush=True)
        _run_batches(missing, "recover")
        still = [s for s in symbols if s not in out]
        print(f"[hist] after recovery: {len(out)}/{len(symbols)} have data, "
              f"{len(still)} still missing", flush=True)
    return out


def _fund_one(symbol: str) -> dict:
    """Slow-changing fundamentals for one symbol from .info, with rate-limit backoff."""
    delay = config.BACKOFF_BASE
    info = {}
    for attempt in range(config.MAX_RETRIES + 1):
        try:
            info = yf.Ticker(to_yf(symbol)).info
            break
        except YFRateLimitError:
            if attempt == config.MAX_RETRIES:
                break
            time.sleep(delay)
            delay *= 2
        except Exception:
            break
    return {
        "symbol": symbol,
        "market_cap_raw": info.get("marketCap"),
        "shares_out": info.get("sharesOutstanding"),
        "sector": info.get("sector"),
        "industry": info.get("industry"),
        "high_52w_info": info.get("fiftyTwoWeekHigh"),
        "low_52w_info": info.get("fiftyTwoWeekLow"),
        "fetched_at": datetime.now(timezone.utc).date().isoformat(),
    }


FUND_BLOCK_ABORT = 30   # this many empty .info answers in a row with zero successes = blocked


def cached_fundamentals(symbols):
    """Last cached Yahoo .info rows — NO network. Yahoo .info is no longer pulled (screener gives
    shares/EPS, refreshed on events); this old cache is only a fallback for the rare symbol
    screener has no shares for."""
    cols = ["symbol", "fetched_at", "market_cap_raw", "shares_out", "sector", "industry",
            "high_52w_info", "low_52w_info"]
    cache = pd.read_parquet(config.FUND_CACHE) if config.FUND_CACHE.exists() else pd.DataFrame(columns=cols)
    return cache[cache["symbol"].isin(symbols)].reset_index(drop=True)


def fundamentals(symbols, ttl_days=None, sleep=0.3, log_every=200):
    """Return a fundamentals DataFrame, reusing a disk cache within TTL and only
    re-pulling stale/missing symbols. This is the slow part; TTL keeps daily runs fast."""
    ttl_days = config.FUND_TTL_DAYS if ttl_days is None else ttl_days
    cache = (pd.read_parquet(config.FUND_CACHE)
             if config.FUND_CACHE.exists() else pd.DataFrame(columns=["symbol", "fetched_at"]))
    fresh = set()
    if not cache.empty and ttl_days > 0:
        today = pd.Timestamp.today().normalize()   # tz-naive; matches ISO-date cache
        age = (today - pd.to_datetime(cache["fetched_at"], errors="coerce")).dt.days
        fresh = set(cache.loc[age < ttl_days, "symbol"])

    stale = [s for s in symbols if s not in fresh]
    print(f"[fund] {len(fresh)} fresh in cache, {len(stale)} to (re)fetch (ttl={ttl_days}d)", flush=True)
    rows = []
    got = blocked_streak = 0
    if stale:
        progress.report("Fundamentals (Yahoo .info)", 0, len(stale))
    for i, s in enumerate(stale, 1):
        r = _fund_one(s)
        if r["market_cap_raw"] is None and r["shares_out"] is None:
            # empty answer (Yahoo 401 "Invalid Crumb"/blocked IP, or no coverage): DON'T write it,
            # so the cached shares survive. Circuit-breaker if Yahoo is refusing us outright.
            blocked_streak += 1
            if got == 0 and blocked_streak >= FUND_BLOCK_ABORT:
                print(f"[fund] Yahoo .info returned nothing for the first {blocked_streak} symbols "
                      f"— blocked from this server. Stopping; keeping cached shares (market cap "
                      f"falls back to cached/screener shares x today's price).", flush=True)
                progress.report("Fundamentals (Yahoo .info)", len(stale), len(stale))
                break
        else:
            got += 1
            blocked_streak = 0
            rows.append(r)
        if i % 5 == 0 or i == len(stale):
            progress.report("Fundamentals (Yahoo .info)", i, len(stale))
        if i % log_every == 0:
            print(f"[fund] {i}/{len(stale)} · {got} with data", flush=True)
        time.sleep(sleep)
    if stale:
        print(f"[fund] {got} symbols refreshed from Yahoo; empty answers kept their cached row",
              flush=True)

    updated = pd.DataFrame(rows) if rows else pd.DataFrame(columns=cache.columns)
    merged = (pd.concat([cache[~cache["symbol"].isin(updated.get("symbol", []))], updated],
                        ignore_index=True)
              if not updated.empty else cache)
    merged.to_parquet(config.FUND_CACHE, index=False)
    return merged[merged["symbol"].isin(symbols)].reset_index(drop=True)
