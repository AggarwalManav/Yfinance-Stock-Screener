"""Static sector/industry classification from screener.in (the India-correct, granular,
full-coverage source — far better than Yahoo's GICS and the NSE index CSVs).

Each company page carries the full AMFI/BSE 4-tier breadcrumb:
    Broad Sector  →  Sector  →  Broad Industry  →  Industry
e.g. RELIANCE = Energy / Oil, Gas & Consumable Fuels / Petroleum Products / Refineries & Marketing.

This is a STATIC reference: screener.in is scraped once (politely, ~1 req/s) from a machine
that can reach it, and the result is committed as data/screener_sectors.csv. The daily producer
just joins it onto the snapshot (see pipeline/build.py). Re-run this to refresh the map when the
universe grows; it's resumable — already-fetched symbols are skipped.

    python -m pipeline.screener_sectors            # fill in whatever's missing for the universe
    python -m pipeline.screener_sectors --force    # re-fetch everything from scratch
"""
import argparse
import html
import re
import time

import pandas as pd
import requests

import config
from pipeline import progress

_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36")
_TIERS = ("Broad Sector", "Sector", "Broad Industry", "Industry")
# scr_market_cap_cr + scr_shares let build.py fall back to screener's market cap for the NSE
# microcaps Yahoo .info has no shares/marketCap for (a large chunk of the universe). We store an
# IMPLIED share count (market cap / price at scrape time) rather than the cap itself, so the daily
# snapshot recomputes a fresh cap = daily price × shares — same path as the Yahoo-shares case.
# scr_pe = screener's "Stock P/E" at scrape time; scr_eps = implied earnings-per-share
# (scrape price / P/E) so build.py can recompute a DAILY-FRESH P/E = today's price / EPS —
# same freshness trick as scr_shares for market cap. Empty for loss-makers (no P/E shown).
_COLS = ["symbol", "broad_sector", "sector", "broad_industry", "industry",
         "scr_market_cap_cr", "scr_shares", "scr_pe", "scr_eps", "fetched_at"]
# the classification breadcrumb: <a href="/market/IN.../" ... title="Sector">Financial Services</a>
_LINK_RE = re.compile(
    r'<a href="/market/IN[^"]+"[^>]*title="(Broad Sector|Sector|Broad Industry|Industry)"[^>]*>'
    r'([^<]+)</a>')


def _slugcol(tier):
    return tier.lower().replace(" ", "_")


def _num_after(label, text):
    """The number from screener's top-ratios list for a given label (e.g. 'Market Cap' -> 1388.0,
    'Current Price' -> 1625.0). Indian comma-grouping stripped. None if absent."""
    m = re.search(r'<span class="name">\s*' + re.escape(label) +
                  r'\s*</span>.*?<span class="number">\s*([\d,]+(?:\.\d+)?)\s*</span>', text, re.S)
    return float(m.group(1).replace(",", "")) if m else None


def fetch_one(session, symbol):
    """Return {broad_sector, sector, broad_industry, industry, scr_market_cap_cr, scr_shares} for
    a symbol, or {} if the page carries neither a classification nor a market cap (unknown/new
    symbol). Raises on HTTP 429 so the caller can back off."""
    r = session.get(f"https://www.screener.in/company/{symbol}/", timeout=15)
    if r.status_code == 429:
        raise RuntimeError("429")
    if not r.ok:
        return {}
    found = {html.unescape(t): html.unescape(v.strip()) for t, v in _LINK_RE.findall(r.text)}
    mc = _num_after("Market Cap", r.text)          # ₹ Cr
    price = _num_after("Current Price", r.text)
    pe = _num_after("Stock P/E", r.text)           # absent for loss-making companies
    shares = round(mc * 1e7 / price) if (mc and price) else None
    eps = round(price / pe, 4) if (pe and price and pe > 0) else None   # implied EPS for freshness
    if not found and mc is None:
        return {}
    out = {_slugcol(t): found.get(t, "") for t in _TIERS}
    out["scr_market_cap_cr"] = mc if mc is not None else ""
    out["scr_shares"] = shares if shares is not None else ""
    out["scr_pe"] = pe if pe is not None else ""
    out["scr_eps"] = eps if eps is not None else ""
    return out


def _load_existing():
    if config.SCREENER_SECTORS.exists():
        df = pd.read_csv(config.SCREENER_SECTORS, dtype=str).fillna("")
        return {r["symbol"]: r.to_dict() for _, r in df.iterrows()}
    return {}


def _save(rows):
    (pd.DataFrame([rows[s] for s in sorted(rows)], columns=_COLS)
     .to_csv(config.SCREENER_SECTORS, index=False))


def refresh(symbols, pace=1.0, force=False, save_every=25, max_backoff=5):
    """Scrape screener.in for `symbols`, resumable. Skips symbols already in the CSV unless
    `force`. Saves incrementally every `save_every` fetches so a long run is crash-safe.
    Returns a summary dict."""
    rows = {} if force else _load_existing()
    # re-fetch a symbol if it's unseen, OR we don't yet have its market cap, OR it predates the
    # P/E columns. The P/E check keys on the COLUMN being ABSENT (`"scr_pe" not in row`), not on an
    # empty value — so this migration visits each old row exactly once, and loss-makers (legitimately
    # blank P/E, but with the key present after that visit) are never re-fetched on later runs.
    todo = [s for s in symbols
            if s not in rows
            or not str(rows[s].get("scr_market_cap_cr", "")).strip()
            or "scr_pe" not in rows[s]]
    print(f"[screener] {len(rows)} already classified · {len(todo)} to fetch", flush=True)
    session = requests.Session()
    session.headers.update({"User-Agent": _UA, "Accept-Language": "en-US,en;q=0.9"})

    classified = empty = err = 0
    if todo:
        progress.report("screener.in scrape", 0, len(todo))
    for i, sym in enumerate(todo, 1):
        backoff = 20.0
        for attempt in range(max_backoff + 1):
            try:
                d = fetch_one(session, sym)
                rows[sym] = {"symbol": sym, "fetched_at": pd.Timestamp.now("UTC").isoformat(),
                             **{c: d.get(c, "") for c in _COLS[1:-1]}}
                if d:
                    classified += 1
                else:
                    empty += 1
                break
            except RuntimeError:                       # 429 — back off and retry
                if attempt < max_backoff:
                    print(f"[screener] {sym}: 429, backing off {backoff:.0f}s", flush=True)
                    time.sleep(backoff); backoff *= 2
                else:
                    err += 1
                    print(f"[screener] {sym}: giving up after {max_backoff} 429s", flush=True)
            except Exception as e:
                err += 1
                print(f"[screener] {sym}: ERR {type(e).__name__} {str(e)[:60]}", flush=True)
                break
        progress.report("screener.in scrape", i, len(todo))
        if i % save_every == 0:
            _save(rows)
            print(f"[screener] {i}/{len(todo)} · {classified} classified · {empty} empty · "
                  f"{err} err · saved", flush=True)
        time.sleep(pace)

    _save(rows)
    summary = {"total": len(rows), "fetched": len(todo), "classified": classified,
               "empty": empty, "err": err}
    print(f"[screener] done — {summary}", flush=True)
    return summary


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="re-fetch every symbol from scratch")
    ap.add_argument("--pace", type=float, default=1.0, help="seconds between requests")
    ap.add_argument("--limit", type=int, default=None, help="first N symbols (dev)")
    a = ap.parse_args()
    syms = pd.read_csv(config.UNIVERSE_CSV)["symbol"].dropna().astype(str).tolist()
    if a.limit:
        syms = syms[:a.limit]
    refresh(syms, pace=a.pace, force=a.force)
