"""Self-refreshing NSE equity universe (credential-free, cloud-reachable).

The authoritative NSE list (EQUITY_L.csv) is geoblocked from cloud IPs — the very reason
this project uses Yahoo. Instead we derive the main-board equity universe from two PUBLIC,
no-auth instrument masters that ARE reachable from any IP (incl. GitHub Actions):

  • Angel One scrip master  → NSE symbols in the equity series (-EQ / -BE). Clean of the
                              bonds/SDLs that pollute a raw segment dump, but includes ETFs.
  • Upstox instrument dump  → tradingsymbol → ISIN. Company shares carry ISIN prefix `INE`;
                              ETFs/funds carry `INF`. Intersecting on `INE` drops the ETFs.

Angel ∩ (Upstox ISIN startswith INE) ≈ the NSE main-board equity list, IPOs included the day
they list. Best-effort with a safety guard: on any fetch failure or an implausibly small
result, the existing committed universe.csv is kept rather than clobbered.
"""
import config

ANGEL_SCRIP_URL = ("https://margincalculator.angelbroking.com/"
                   "OpenAPI_File/files/OpenAPIScripMaster.json")
UPSTOX_URL = "https://assets.upstox.com/market-quote/instruments/exchange/complete.csv.gz"
EQUITY_SUFFIXES = ("-EQ", "-BE")   # NSE main-board equity series (EQ + trade-to-trade BE)
MIN_PLAUSIBLE = 2000               # below this we assume a bad pull and keep the old file
_UA = {"User-Agent": "nse-screener/1.0"}


def _fetch_angel(timeout=60):
    import requests
    r = requests.get(ANGEL_SCRIP_URL, timeout=timeout, headers=_UA)
    r.raise_for_status()
    return r.json()


def _fetch_upstox_isin(timeout=60):
    """tradingsymbol -> ISIN for the NSE cash segment, from Upstox's public gzipped CSV."""
    import csv
    import gzip
    import io
    import requests
    r = requests.get(UPSTOX_URL, timeout=timeout, headers=_UA)
    r.raise_for_status()
    out = {}
    with gzip.open(io.BytesIO(r.content), "rt") as f:
        for row in csv.DictReader(f):
            ik = row.get("instrument_key", "")
            if ik.startswith("NSE_EQ|"):
                out[row.get("tradingsymbol", "")] = ik.split("|")[1]
    return out


def refresh_universe(write=True, min_count=MIN_PLAUSIBLE):
    """Rebuild data/universe.csv (symbol,name,isin) from Angel ∩ Upstox. Returns an info
    dict {source, written, total, added, removed, note}. Never raises."""
    import pandas as pd
    info = {"source": "angelone∩upstox", "written": False, "total": 0,
            "added": [], "removed": [], "note": ""}
    try:
        angel = _fetch_angel()
        isin_map = _fetch_upstox_isin()
    except Exception as e:
        info["note"] = f"provider fetch failed ({e}); kept existing universe"
        return info
    if not isin_map:
        info["note"] = "ISIN map empty; kept existing universe as a safety guard"
        return info

    rows, seen = [], set()
    for it in angel:
        if it.get("exch_seg") != "NSE":
            continue
        sym = str(it.get("symbol", ""))
        if not sym.endswith(EQUITY_SUFFIXES):
            continue
        base = sym.rsplit("-", 1)[0]
        name = str(it.get("name", "")).strip()
        if not base or base in seen or base.endswith("-RE"):     # skip dups + rights entitlements
            continue
        if "TEST" in base.upper() or "NSETEST" in name.upper():
            continue
        isin = isin_map.get(base, "")
        if not isin.startswith("INE"):                           # company equity only (drop INF ETFs/funds)
            continue
        seen.add(base)
        rows.append({"symbol": base, "name": name, "isin": isin})

    new = pd.DataFrame(rows).sort_values("symbol").reset_index(drop=True)
    info["total"] = len(new)
    if len(new) < min_count:
        info["note"] = (f"only {len(new)} equities parsed (<{min_count}) — kept existing "
                        "universe as a safety guard")
        return info

    old = set()
    if config.UNIVERSE_CSV.exists():
        try:
            old = set(pd.read_csv(config.UNIVERSE_CSV)["symbol"].astype(str))
        except Exception:
            old = set()
    ns = set(new["symbol"])
    info["added"] = sorted(ns - old)
    info["removed"] = sorted(old - ns)
    if write:
        new.to_csv(config.UNIVERSE_CSV, index=False)
        info["written"] = True
    info["note"] = (f"{len(new)} equities · +{len(info['added'])} new / "
                    f"-{len(info['removed'])} delisted vs previous")
    return info


if __name__ == "__main__":
    i = refresh_universe()
    print(i["note"])
    if i["added"]:
        print("new:", ", ".join(i["added"][:30]) + (" …" if len(i["added"]) > 30 else ""))
