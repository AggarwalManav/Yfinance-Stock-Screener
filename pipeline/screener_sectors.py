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

_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36")
_TIERS = ("Broad Sector", "Sector", "Broad Industry", "Industry")
_COLS = ["symbol", "broad_sector", "sector", "broad_industry", "industry", "fetched_at"]
# the classification breadcrumb: <a href="/market/IN.../" ... title="Sector">Financial Services</a>
_LINK_RE = re.compile(
    r'<a href="/market/IN[^"]+"[^>]*title="(Broad Sector|Sector|Broad Industry|Industry)"[^>]*>'
    r'([^<]+)</a>')


def _slugcol(tier):
    return tier.lower().replace(" ", "_")


def fetch_one(session, symbol):
    """Return {broad_sector, sector, broad_industry, industry} for a symbol, or {} if the page
    has no classification (brand-new IPOs) / symbol unknown to screener. Raises on HTTP 429 so
    the caller can back off."""
    r = session.get(f"https://www.screener.in/company/{symbol}/", timeout=15)
    if r.status_code == 429:
        raise RuntimeError("429")
    if not r.ok:
        return {}
    found = {html.unescape(t): html.unescape(v.strip()) for t, v in _LINK_RE.findall(r.text)}
    if not found:
        return {}
    return {_slugcol(t): found.get(t, "") for t in _TIERS}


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
    todo = [s for s in symbols if s not in rows]
    print(f"[screener] {len(rows)} already classified · {len(todo)} to fetch", flush=True)
    session = requests.Session()
    session.headers.update({"User-Agent": _UA, "Accept-Language": "en-US,en;q=0.9"})

    classified = empty = err = 0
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
