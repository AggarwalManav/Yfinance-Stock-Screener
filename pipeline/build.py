"""Build the daily_snapshot.parquet the dashboard expects, from Yahoo history +
fundamentals. Reproduces the column contract of the original NSE-Screener snapshot so
that dashboard runs unchanged — but every number here comes from yfinance.
"""
import re

import numpy as np
import pandas as pd

import config
from pipeline import taxonomy


def _slug(s):
    return re.sub(r"[^a-z0-9]+", "-", str(s).lower()).strip("-") if s else "unknown"


def _universe_names():
    """symbol -> company name from data/universe.csv (sourced from Upstox). Authoritative and
    gap-free, unlike Yahoo's sparse longName. Returns {} if the file/column is unavailable."""
    try:
        u = pd.read_csv(config.UNIVERSE_CSV)
        if "name" in u.columns:
            return dict(zip(u["symbol"].astype(str), u["name"].astype(str)))
    except Exception:
        pass
    return {}


def _screener_classification():
    """symbol -> screener.in 4-tier classification (broad_sector/sector/broad_industry/industry),
    from the local static map (pipeline/screener_sectors.py builds it). India-correct and
    granular — the preferred taxonomy. Returns None if the file isn't present yet."""
    try:
        s = pd.read_csv(config.SCREENER_SECTORS, dtype=str).fillna("")
        s = taxonomy.fill(s)      # screener omits the top 2 tiers on ~8% of pages
        return s.drop_duplicates("symbol").set_index("symbol")
    except Exception:
        return None


def _per_symbol(sym, h):
    """Derive the price/volume/momentum/52w fields for one symbol's OHLCV frame."""
    closes = h["close"].to_numpy(dtype="float64")
    vols = h["volume"].to_numpy(dtype="float64")
    n = len(closes)

    tail6 = closes[-6:]
    rets5 = [round((tail6[i] / tail6[i - 1] - 1) * 100, 2)
             for i in range(1, len(tail6)) if tail6[i - 1]]
    wk_vol = float(vols[-5:].sum()) if n else 0.0
    mo_vol = float(vols[-21:].sum()) if n else 0.0

    # history is now the FULL series (period="max"): slice the trailing year for the "52-week"
    # levels, and use the whole series for all-time high/low.
    h52 = h.tail(config.DAYS_52W)
    price = round(float(closes[-1]), 2)
    low_52w = round(float(h52["low"].min()), 2)
    low_all = round(float(h["low"].min()), 2)

    def _d(idx):   # Timestamp index label -> ISO date string (None on empty history)
        return idx.date().isoformat() if n else None

    return {
        "symbol": sym,
        "asof": h.index[-1].date().isoformat(),
        "price": price,
        "daily_volume": int(vols[-1]) if n else 0,
        "weekly_volume": int(wk_vol),
        "weekly_avg_volume": int(round(wk_vol / 5)),
        "monthly_volume": int(mo_vol),
        "weekly_avg": round(float(closes[-5:].mean()), 2) if n else None,
        "monthly_avg": round(float(closes[-21:].mean()), 2) if n else None,
        "last5_prices": [round(float(x), 2) for x in closes[-5:]],
        "daily_ret_5": rets5,
        "up_days_5": int(sum(1 for r in rets5 if r > 0)),
        "days_compared": len(rets5),
        "high_52w_calc": round(float(h52["high"].max()), 2),
        "low_52w_calc": low_52w,
        "pct_from_low_52w": round((price / low_52w - 1) * 100, 2) if low_52w else None,
        "high_52w_date": _d(h52["high"].idxmax()) if n else None,
        "low_52w_date": _d(h52["low"].idxmin()) if n else None,
        "high_all_calc": round(float(h["high"].max()), 2),
        "low_all_calc": low_all,
        "pct_from_low_all": round((price / low_all - 1) * 100, 2) if low_all else None,
        "high_all_date": _d(h["high"].idxmax()) if n else None,
        "low_all_date": _d(h["low"].idxmin()) if n else None,
        # listing_date = the FIRST bar of the Yahoo OHLCV history (not .info). Exact for recent
        # IPOs; for very old stocks it's "first date Yahoo has prices", which can post-date the
        # true listing. Made STICKY in the daily build (see apply_sticky_listing) so it's computed
        # once per symbol and never recomputed/drifts. listing_age_days drives the "listed within
        # last N" filter.
        "listing_date": _d(h.index[0]) if n else None,
        "listing_age_days": int((h.index[-1] - h.index[0]).days) if n else None,
        "history_days": n,
        "full_history": bool(n >= config.MIN_FULL_HISTORY_DAYS),
    }


def _per_symbol_frame(hist: dict, fund: pd.DataFrame) -> pd.DataFrame:
    """Row-independent fields: per-symbol price/volume/52w + market cap + taxonomy.
    No cross-sectional stats here, so this can be built for a subset and later merged
    with prior rows before ranks are recomputed (used by the retry-missing path)."""
    base = pd.DataFrame([_per_symbol(s, h) for s, h in hist.items() if len(h)])
    if base.empty:
        return base

    df = base.merge(fund, on="symbol", how="left")

    # --- market cap: prefer Yahoo's marketCap, else price * shares ---
    mc_live = pd.to_numeric(df["market_cap_raw"], errors="coerce") / 1e7   # ₹ -> ₹ Cr
    shares = pd.to_numeric(df["shares_out"], errors="coerce")
    mc_calc = df["price"] * shares / 1e7
    df["market_cap_cr"] = mc_live.where(mc_live.notna(), mc_calc).round(2)
    df["market_cap_cr_live"] = mc_calc.round(2)
    df["shares_used"] = shares
    df["shares_source"] = np.where(shares.notna(), "yahoo", None)

    df = _apply_taxonomy(df)

    # --- company name (from the universe file; falls back to the symbol) ---
    df["company_name"] = df["symbol"].map(_universe_names()).fillna(df["symbol"])
    return df


def _apply_taxonomy(df):
    """Set the sector/industry taxonomy: Yahoo (always present) under yf_*, plus the preferred
    screener.in overlay under scr_*, with the display columns defaulting to screener-where-present
    and falling back to Yahoo. Price-independent, so it can be re-applied to an existing snapshot
    (see retag()). Expects df to carry raw Yahoo `sector`/`industry` on first call; subsequent
    calls read yf_* if already materialised."""
    df = df.copy()
    base_sector = df["yf_sector"] if "yf_sector" in df.columns else df.get("sector")
    base_ind = df["yf_industry"] if "yf_industry" in df.columns else df.get("industry")
    df["yf_sector"] = base_sector.fillna("Unknown")
    df["yf_industry"] = base_ind.fillna("Unknown")

    scr = _screener_classification()
    for col, src in [("scr_broad_sector", "broad_sector"), ("scr_sector", "sector"),
                     ("scr_broad_industry", "broad_industry"), ("scr_industry", "industry")]:
        df[col] = (df["symbol"].map(scr[src]) if scr is not None and src in scr.columns
                   else "").astype(object)
        df[col] = df[col].fillna("")

    # Display taxonomy comes ONLY from screener.in — the single source of truth for Indian
    # sector/industry (no Yahoo fallback; the toggle is gone). A symbol screener hasn't
    # classified yet reads "Unknown" and self-heals on the next daily run (which scrapes any
    # missing symbol). Yahoo's yf_sector/yf_industry are kept purely for reference/debugging.
    # Breadcrumb: Broad Sector (macro) › Sector › Broad Industry (industry) › Industry (basic).
    df["macro"] = df["scr_broad_sector"].replace("", "Unknown").fillna("Unknown")
    df["sector"] = df["scr_sector"].replace("", "Unknown").fillna("Unknown")
    df["industry"] = df["scr_broad_industry"].replace("", "Unknown").fillna("Unknown")
    df["basic_industry"] = df["scr_industry"].replace("", "Unknown").fillna("Unknown")
    df["sector_code"] = df["sector"].map(_slug)
    return df


def retag(existing: pd.DataFrame) -> pd.DataFrame:
    """Re-apply the taxonomy to an existing snapshot from the local screener.in map, with no
    Yahoo pull (classification is static and price-independent). Recomputes cross-sectional fields
    since sector grouping may change."""
    return _cross_section(_apply_taxonomy(existing))


def apply_sticky_listing(df: pd.DataFrame, prior: pd.DataFrame) -> pd.DataFrame:
    """Listing date is static, so compute it ONCE and keep it: for every symbol the prior snapshot
    already has a listing_date for, carry that value forward unchanged; only symbols missing one
    (brand-new to the dataset) take the freshly-computed OHLCV first-bar date. This makes the fill
    incremental and stops the date drifting if Yahoo's history depth shifts. listing_age_days is
    then recomputed from the (sticky) listing_date vs today's asof so the 'listed within N' filter
    stays current."""
    df = df.copy()
    if prior is not None and "listing_date" in prior.columns:
        pmap = (prior.dropna(subset=["listing_date"]).drop_duplicates("symbol")
                .set_index("symbol")["listing_date"])
        keep = df["symbol"].map(pmap)
        df["listing_date"] = keep.where(keep.notna(), df.get("listing_date"))
    if "listing_date" in df.columns:
        age = (pd.to_datetime(df["asof"], errors="coerce")
               - pd.to_datetime(df["listing_date"], errors="coerce")).dt.days
        df["listing_age_days"] = age.astype("Int64")
    return df


def _fill_screener_mcap(df: pd.DataFrame) -> pd.DataFrame:
    """Market cap = today's price × screener.in shares, for EVERY symbol screener has shares for.
    screener is the shares source (re-scraped on new listing / split / bonus / demerger / results —
    see pipeline/events.py); we store an implied share count (cap / scrape-time price) so the cap
    stays daily-fresh. Yahoo .info shares (old cache, no longer pulled) are only a fallback for the
    rare symbol screener has no shares for. Idempotent, so safe inside _cross_section."""
    scr = _screener_classification()
    if scr is None or "scr_shares" not in scr.columns:
        return df
    df = df.copy()
    scr_sh = pd.to_numeric(df["symbol"].map(scr["scr_shares"]), errors="coerce")
    need = scr_sh.notna()
    if not need.any():
        return df
    mc = (pd.to_numeric(df["price"], errors="coerce") * scr_sh / 1e7).round(2)
    df.loc[need, "shares_used"] = scr_sh[need]
    df.loc[need, "market_cap_cr"] = mc[need]
    df.loc[need, "market_cap_cr_live"] = mc[need]
    df.loc[need, "shares_source"] = "screener"
    return df


def _fill_screener_pe(df: pd.DataFrame) -> pd.DataFrame:
    """P/E for every stock, from screener.in. We stored an implied EPS (scrape price / scrape P/E)
    in the local map, so here we recompute a DAILY-FRESH P/E = today's price / EPS — same
    freshness trick as the market-cap fallback. NaN where EPS is missing (loss-makers screener
    shows no P/E for, or symbols not yet scraped). Idempotent, so safe inside _cross_section."""
    df = df.copy()
    scr = _screener_classification()
    if scr is None or "scr_eps" not in scr.columns:
        df["pe_ratio"] = np.nan
        return df
    eps = pd.to_numeric(df["symbol"].map(scr["scr_eps"]), errors="coerce")
    price = pd.to_numeric(df["price"], errors="coerce")
    df["pe_ratio"] = (price / eps).where(eps.notna() & (eps > 0)).round(2)
    return df


def _cross_section(df: pd.DataFrame) -> pd.DataFrame:
    """Compute the cross-sectional fields (ranks, cap tier, sector leader/peers, alerts)
    over the WHOLE frame. Idempotent — safe to recompute after rows are added/replaced."""
    df = _fill_screener_mcap(df)
    df = _fill_screener_pe(df)
    # --- overall market-cap rank + SEBI-style cap tier ---
    df = df.sort_values("market_cap_cr", ascending=False, na_position="last").reset_index(drop=True)
    df["mcap_rank_overall"] = df["market_cap_cr"].rank(ascending=False, method="first").astype("Int64")
    rank = df["mcap_rank_overall"]
    df["cap_tag"] = np.select(
        [(rank <= config.LARGE_CAP_MAX_RANK).fillna(False).to_numpy(dtype=bool),
         (rank <= config.MID_CAP_MAX_RANK).fillna(False).to_numpy(dtype=bool)],
        ["large", "mid"], default="small")

    # --- rivals & within-group rank at the DEEPEST tier (basic_industry) ---
    # Rivals/rankings must be like-for-like: airlines ranked against airlines, not all of
    # transport. The peer group is the deepest classification tier, keyed by peer_code.
    df["peer_code"] = df["basic_industry"].map(_slug)
    df["mcap_rank_in_peer"] = (df.groupby("peer_code")["market_cap_cr"]
                               .rank(ascending=False, method="first").astype("Int64"))
    leader = (df.sort_values("market_cap_cr", ascending=False)
              .groupby("peer_code")["symbol"].first())
    df["peer_leader"] = df["peer_code"].map(leader)
    peers = (df.sort_values("market_cap_cr", ascending=False)
             .groupby("peer_code")["symbol"]
             .apply(lambda s: list(s.head(config.PEERS_TOP_N))))
    df["peer_top"] = df["peer_code"].map(peers)
    df["peer_group_level"] = "basic_industry"
    df["peer_group_name"] = df["basic_industry"]

    # --- alerts / event flags ---
    df["alert_tags"] = df["full_history"].map(lambda ok: [] if ok else ["INSUFFICIENT_HISTORY"])
    df["event_flag"] = np.where(df["full_history"], "", "INSUFFICIENT_HISTORY")

    return df


def build(hist: dict, fund: pd.DataFrame) -> pd.DataFrame:
    base = _per_symbol_frame(hist, fund)
    return base if base.empty else _cross_section(base)


def build_recovered(existing: pd.DataFrame, hist_new: dict, fund: pd.DataFrame) -> pd.DataFrame:
    """Retry-missing path: build rows for the newly-recovered symbols, splice them into
    the existing snapshot (replacing any same-symbol rows), and recompute cross-sectional
    ranks over the combined set so ranks/leaders stay correct. If nothing was recovered,
    return the existing snapshot unchanged."""
    new_rows = _per_symbol_frame(hist_new, fund)
    if new_rows.empty:
        return existing
    keep = existing[~existing["symbol"].isin(new_rows["symbol"])]
    combined = pd.concat([keep, new_rows], ignore_index=True)
    return _cross_section(combined)


def build_fund_recovered(existing: pd.DataFrame, fund: pd.DataFrame) -> pd.DataFrame:
    """Fundamentals-retry path: refresh shares/market cap for the symbols in `fund` using their
    EXISTING price rows (no OHLCV re-pull), then recompute cross-sectional ranks over the whole
    frame. Only the recovered symbols' rows are touched — every other row is left as-is. Mirrors
    the market-cap logic in _per_symbol_frame (prefer Yahoo marketCap, else price * shares)."""
    if fund is None or fund.empty:
        return existing
    df = existing.copy()
    f = fund.drop_duplicates("symbol").set_index("symbol")
    sym = df["symbol"]
    hit = sym.isin(f.index)
    new_sh = sym.map(pd.to_numeric(f["shares_out"], errors="coerce"))
    mc_live = sym.map(pd.to_numeric(f.get("market_cap_raw"), errors="coerce") / 1e7)   # ₹ -> ₹ Cr
    price = pd.to_numeric(df["price"], errors="coerce")
    mc_calc = price * new_sh / 1e7
    mc = mc_live.where(mc_live.notna(), mc_calc)
    df.loc[hit, "shares_used"] = new_sh[hit]
    df.loc[hit, "market_cap_cr_live"] = mc_calc[hit].round(2)
    df.loc[hit, "market_cap_cr"] = mc[hit].round(2)
    df.loc[hit, "shares_source"] = np.where(new_sh[hit].notna(), "yahoo", None)
    return _cross_section(df)


def build_and_save(hist: dict, fund: pd.DataFrame) -> pd.DataFrame:
    prior = pd.read_parquet(config.SNAPSHOT) if config.SNAPSHOT.exists() else None
    df = build(hist, fund)
    df = apply_sticky_listing(df, prior)   # keep existing listing dates; only fill new symbols
    df.to_parquet(config.SNAPSHOT, index=False)
    print(f"[build] wrote {len(df)} rows x {len(df.columns)} cols -> {config.SNAPSHOT}")
    return df
