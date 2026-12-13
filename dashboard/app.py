"""Streamlit dashboard over the daily snapshot — three views (sidebar radio):

  📊 Screener        the staged momentum/volume funnel (universe → market-cap shortlist)
  🏢 Sector analysis universe → grouped by sector → top-5 leaders per sector, near-low tagged
  📉 52-week lows    every stock trading within a ±% band of its 52-week low, closest first
  🔄 Data refresh    run the producer jobs on this computer (dashboard/jobs.py) and see how
                     much of the universe came through (from data/run_report.json)

Tables are native st.dataframe with a multiselect filter bar above each one (pick sector /
cap tier / industry from a list). Click any row to open that stock's detail page. Prices are
split/bonus adjusted (auto_adjust), so there is no separate events ledger.

Run:  streamlit run dashboard/app.py
"""
import json
import re
import sys
import time
from pathlib import Path

import pandas as pd
import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config
from dashboard import jobs

st.set_page_config(page_title="NSE Momentum Screener", layout="wide")

# ---------------------------------------------------------- Watchlists (local CSV)
# Watchlists live in data/watchlists.csv (schema: list_name,symbol) on this computer. The file is
# the ONLY copy: every add/remove/create/delete reads it, changes it and writes it back at once
# (atomic temp-file swap), so there's no Save button and two open tabs can never disagree.
WATCHLISTS_CSV = config.SNAPSHOT.parent / "watchlists.csv"
_WL_COL = "Watchlist"          # the df column the in-row add/remove button renders under


def _watchlists_from_text(text):
    """Parse watchlists CSV text -> {list_name: [symbols]}. Empty lists are preserved via a
    sentinel row with a blank symbol. Returns {} on unparseable/empty input."""
    import io
    try:
        w = pd.read_csv(io.StringIO(text), dtype=str).fillna("")
    except Exception:
        return {}
    out = {}
    for name, g in w.groupby("list_name"):
        name = str(name).strip()
        if not name:
            continue
        out.setdefault(name, [])
        for s in g["symbol"].astype(str):
            s = s.strip()
            if s and s not in out[name]:
                out[name].append(s)
    return out


def _read_watchlists_file():
    """{list_name: [symbols]} from data/watchlists.csv; {} when absent/unreadable."""
    if not WATCHLISTS_CSV.exists():
        return {}
    try:
        return _watchlists_from_text(WATCHLISTS_CSV.read_text())
    except Exception:
        return {}


_WL_CACHE = {}


def _watchlists():
    """All watchlists, straight from the CSV. Cached on the file's mtime+size, so the many
    tables per page don't re-parse it; any write changes the mtime and invalidates the cache.
    Treat as read-only — mutators work on a copy via _wl_edit()."""
    try:
        stt = WATCHLISTS_CSV.stat()
        sig = (stt.st_mtime_ns, stt.st_size)
    except OSError:
        return {}
    if _WL_CACHE.get("sig") != sig:
        _WL_CACHE.update(sig=sig, data=_read_watchlists_file())
    return _WL_CACHE["data"]


def _wl_to_df(data):
    rows = []
    for name, syms in data.items():
        if syms:
            rows += [{"list_name": name, "symbol": s} for s in syms]
        else:
            rows.append({"list_name": name, "symbol": ""})     # keep empty lists
    return pd.DataFrame(rows, columns=["list_name", "symbol"])


def _active_list():
    """The watchlist the in-row ☆ buttons target. Read-only (never writes session_state, so it's
    safe to call during render); falls back to the first list. None when no list exists yet."""
    data = _watchlists()
    al = st.session_state.get("active_list")
    return al if al in data else next(iter(data), None)


def _wl_edit(fn):
    """Read the file, apply fn(data) to a copy, write it straight back (temp file + os.replace,
    so a crash mid-write can't corrupt the lists). On failure the change is dropped and a red
    error is shown on the next render. Returns True when written."""
    import os
    data = {k: list(v) for k, v in _read_watchlists_file().items()}
    if fn(data) is False:                       # fn may veto (nothing to change)
        return False
    try:
        WATCHLISTS_CSV.parent.mkdir(parents=True, exist_ok=True)
        tmp = WATCHLISTS_CSV.with_suffix(".csv.tmp")
        tmp.write_text(_wl_to_df(data).to_csv(index=False))
        os.replace(tmp, WATCHLISTS_CSV)
    except Exception as e:
        st.session_state["_wl_error"] = f"❌ Couldn't save data/watchlists.csv — change not kept: {e}"
        return False
    return True


def _wl_add_from_form():
    """on_click for '+ Add list' — runs before the next render, so setting active_list (the
    sidebar selectbox's key) here is safe."""
    name = str(st.session_state.get("new_wl_name", "")).strip()

    def f(data):
        if not name or name in data:
            return False
        data[name] = []
    if _wl_edit(f):
        st.session_state.active_list = name


def wl_delete_list(name):
    def f(data):
        if name not in data:
            return False
        data.pop(name)
    if _wl_edit(f) and st.session_state.get("active_list") == name:
        st.session_state.active_list = next(iter(_watchlists()), None)


def wl_toggle(list_name, sym):
    def f(data):
        if list_name not in data:
            return False
        lst = data[list_name]
        lst.remove(sym) if sym in lst else lst.append(sym)
    _wl_edit(f)


def wl_remove(list_name, sym):
    def f(data):
        if list_name not in data or sym not in data[list_name]:
            return False
        data[list_name].remove(sym)
    _wl_edit(f)


def _row_of(statekey):
    """ButtonColumn stores a click-state object (or dict) with the clicked display-row index."""
    cs = st.session_state.get(statekey)
    row = getattr(cs, "row", None)
    if row is None and isinstance(cs, dict):
        row = cs.get("row")
    return row


def _wl_click(statekey, listkey):
    """In-row add/remove callback: clicked row -> symbol -> toggle in the ACTIVE list."""
    row, syms, al = _row_of(statekey), st.session_state.get(listkey, []), _active_list()
    if al and row is not None and 0 <= row < len(syms):
        wl_toggle(al, syms[row])


def _wl_remove_click(name, statekey, listkey):
    """In-row remove callback on a watchlist's own table."""
    row, syms = _row_of(statekey), st.session_state.get(listkey, [])
    if row is not None and 0 <= row < len(syms):
        wl_remove(name, syms[row])


def _int_button(table_key, symbols):
    """In-row add/remove toggle for the ACTIVE watchlist. Returns (labels, state_key, cfg), or
    (None, None, None) when there's no list yet (caller then omits the column)."""
    al = _active_list()
    if not al:
        return None, None, None
    symbols = list(symbols)
    listkey, statekey = f"wl_syms_{table_key}", f"wl_click_{table_key}"
    st.session_state[listkey] = symbols
    cur = set(_watchlists().get(al, []))
    labels = ["★ In list" if s in cur else "☆ Add" for s in symbols]
    cfg = st.column_config.ButtonColumn(al, width="small", key=statekey,
                                        help=f"Add/remove this stock from “{al}”",
                                        on_click=_wl_click, args=(statekey, listkey))
    return labels, statekey, cfg


_BADGE = {"IPO/NEW": "🟢", "SPLIT": "🟣", "BONUS": "🔵", "RIGHTS": "🟠",
          "DIVIDEND": "🟡", "DELISTED": "🔴", "INSUFFICIENT_HISTORY": "⚠️"}


def _tags_str(tags):
    if tags is None or len(tags) == 0:
        return ""
    return " ".join(f"{_BADGE.get(t, '•')} {t}" for t in tags)


@st.cache_data(ttl=300)
def load():
    return pd.read_parquet(config.SNAPSHOT) if config.SNAPSHOT.exists() else None


@st.cache_data(ttl=300)
def load_financials():
    from pipeline import screener_sectors
    return screener_sectors.load_financials()


@st.cache_data(ttl=60)
def load_report():
    """The producer's last-run tally (counts + missing symbols). Absent until the first
    run has written it — callers must handle None."""
    try:
        return json.loads(config.RUN_REPORT.read_text()) if config.RUN_REPORT.exists() else None
    except Exception:
        return None


def _asof(df):
    """Dominant (modal) session date — the vintage most of the universe shares. Robust to a
    few symbols carrying a stray later bar (e.g. a holiday tick) that `.max()` would surface."""
    if "asof" not in df.columns or df.empty:
        return "?"
    return str(df["asof"].value_counts().idxmax())


def _freshness_banner(asof):
    """Calm freshness signal every viewer sees. Green when the snapshot is the latest
    trading day, amber when the daily update looks stale. Business-day aware."""
    try:
        d = pd.to_datetime(asof).normalize()
    except Exception:
        st.caption(f"Data as of {asof}.")
        return
    today = pd.Timestamp.now().normalize()
    bdays = max(0, len(pd.bdate_range(d, today)) - 1)
    if bdays <= 1:
        st.success(f"✅ Data as of **{d.date()}** — up to date.")
    else:
        st.warning(f"⚠️ Data as of **{d.date()}** — about {bdays} trading days old. "
                   "Press **Refresh data** in the Data-refresh view.")


# --------------------------------------------------------------- data + session
df = load()
if df is None:
    st.title("NSE Momentum Screener")
    st.warning("No snapshot yet. Run: `python run_daily.py`")
    st.stop()

df = df.copy()


def _slug(s):
    return re.sub(r"[^a-z0-9]+", "-", str(s).lower()).strip("-") or "unknown"


if "alert_tags" in df.columns:
    df["alerts"] = df["alert_tags"].map(_tags_str)
# Full taxonomy breadcrumb (macro › sector › broad-industry › industry), repeated tiers collapsed.
_TIER_COLS = [c for c in ("macro", "sector", "industry", "basic_industry") if c in df.columns]


def _collapsed_chain(row):
    out = []
    for c in _TIER_COLS:
        v = str(row[c])
        if v and v != "nan" and (not out or out[-1] != v):
            out.append(v)
    return out


if _TIER_COLS:
    df["hierarchy"] = df[_TIER_COLS].apply(lambda r: " › ".join(_collapsed_chain(r)), axis=1)

# Rivals / within-group rank at the DEEPEST tier, recomputed on the *active* taxonomy so the
# toggle stays honest (airlines vs airlines under either classification, never clubbed).
if "basic_industry" in df.columns and "market_cap_cr" in df.columns:
    df["peer_code"] = df["basic_industry"].map(_slug)
    df["peer_group_name"] = df["basic_industry"]
    df["mcap_rank_in_peer"] = (df.groupby("peer_code")["market_cap_cr"]
                               .rank(ascending=False, method="first").astype("Int64"))
    _peer_leader = (df.sort_values("market_cap_cr", ascending=False)
                    .groupby("peer_code")["symbol"].first())
    df["peer_leader"] = df["peer_code"].map(_peer_leader)

# Upside-to-52w-high + 52w-high-vs-all-time-high relationship. All derived from already-stored
# columns (price, high_52w_calc, high_all_calc, high_52w_date, high_all_date), so this needs no
# re-pull and is correct on the cloud snapshot too.
#   upside_to_52wh  = how far today's price is BELOW the 52-week high (% it would gain to reach it)
#   is_52wh_ath     = the 52-week high IS the all-time high (a lifetime peak was set in the last year)
#   ath_gap_years   = years between the all-time-high date and the 52-week-high date (0 if ATH is recent)
if {"price", "high_52w_calc"} <= set(df.columns):
    _price = pd.to_numeric(df["price"], errors="coerce")
    _h52 = pd.to_numeric(df["high_52w_calc"], errors="coerce")
    df["upside_to_52wh"] = ((_h52 / _price - 1) * 100).round(2)
    if "high_all_calc" in df.columns:
        _hall = pd.to_numeric(df["high_all_calc"], errors="coerce")
        # ATH >= 52w high always; equal (within rounding) ⇒ the 52w high is the all-time high
        df["is_52wh_ath"] = (_h52 >= _hall - 0.01) & _h52.notna() & _hall.notna()
    if {"high_52w_date", "high_all_date"} <= set(df.columns):
        _d52 = pd.to_datetime(df["high_52w_date"], errors="coerce")
        _dall = pd.to_datetime(df["high_all_date"], errors="coerce")
        df["ath_gap_years"] = ((_d52 - _dall).dt.days / 365.0).round(2)

st.session_state.setdefault("detail_symbol", None)
st.session_state.setdefault("nonce", 0)   # bumped on Back -> clears table selections
st.session_state.setdefault("group_view", None)   # {tier: value} of an open group page


# Scroll keeper: remembers how far down each view is scrolled (browser sessionStorage) and puts you
# back there after closing a stock/group page. The logic is compiled INTO THE PARENT PAGE (via
# parent.Function): Streamlit replaces this iframe on reruns, and functions owned by a replaced
# iframe stop running, so nothing long-lived may live in the iframe itself.
_SCROLL_LOGIC = r"""
const P = window, D = document;
const scroller = () => {
  const m = D.querySelector('[data-testid="stMain"]');
  if (m && /(auto|scroll)/.test(P.getComputedStyle(m).overflowY)) return m;
  return D.scrollingElement || D.documentElement;
};
if (!P.__sk) {
  P.__sk = {key: null, h: 0, run: 0};
  D.addEventListener("scroll", (e) => {
    const t = e.target === D ? D.scrollingElement : e.target;
    if (!P.__sk.key || t !== scroller()) return;
    // a height change = Streamlit swapping the page content (the browser clamps scrollTop):
    // not a user scroll, so don't record it
    if (t.scrollHeight !== P.__sk.h) { P.__sk.h = t.scrollHeight; return; }
    P.sessionStorage.setItem("sk:" + P.__sk.key, String(t.scrollTop));
  }, true);
}
const run = ++P.__sk.run;                  // a newer call cancels an older restore loop
P.__sk.key = null;                         // stop recording while we move things
const done = () => { P.__sk.h = scroller().scrollHeight; P.__sk.key = KEY; };
if (MODE === "none") { done(); return; }
const target = MODE === "restore" ? +(P.sessionStorage.getItem("sk:" + KEY) || 0) : 0;
let tries = 0, ok = 0;
const tick = () => {
  if (run !== P.__sk.run) return;
  const s = scroller();
  s.scrollTop = target;
  ok = Math.abs(s.scrollTop - target) < 3 ? ok + 1 : 0;
  if (ok >= 4 || ++tries > 50) return done();    // held ~0.4 s, or give up after ~5 s
  P.setTimeout(tick, 100);
};
tick();
"""
_SCROLL_JS = """<script>
(function () {
  const P = window.parent;
  if (P.__skVer !== %(ver)s) { P.__skFn = new P.Function("KEY", "MODE", %(logic)s); P.__skVer = %(ver)s; }
  P.__skFn(%(key)s, %(mode)s);
})();
</script>"""


def _scroll_keeper(view, record=True):
    """Per-run hook: `view` names what's on screen ("page:…", "group:…", "detail"). Restores the
    remembered scroll after Back, jumps to the top when the view changes, otherwise does nothing.
    Best-effort JS: if Streamlit's page structure changes it silently stops working."""
    ss = st.session_state
    restore = ss.pop("_restore_scroll", False)
    changed = view != ss.get("_last_view")
    ss["_last_view"] = view
    mode = "restore" if (restore and record) else ("top" if changed else "none")
    ss["_sk_nonce"] = ss.get("_sk_nonce", 0) + (mode != "none")   # new html -> iframe re-runs
    js = lambda v: json.dumps(v).replace("</", "<\\/")      # safe inside <script>
    import hashlib
    st.iframe(_SCROLL_JS % {"key": js(view if record else None), "mode": js(mode),
                            "logic": js(_SCROLL_LOGIC),
                            "ver": js(hashlib.md5(_SCROLL_LOGIC.encode()).hexdigest()[:8])}
              + f"<!-- {ss['_sk_nonce']} -->", height=1)


def open_detail(symbol):
    st.session_state.detail_symbol = symbol
    st.rerun()


def close_detail():
    st.session_state.detail_symbol = None
    st.session_state["_restore_scroll"] = True
    st.session_state.nonce += 1
    st.rerun()


# ---------------------------------------------------------- table rendering
# Canonical column order (per Manav's preferred layout): identity → price → 52w low/high →
# upside, all together up front; metrics/volume/mcap in the middle; sector LAST.
_MOMENTUM_COLS = ["symbol", "company_name", "alerts", "price", "low_52w_calc", "high_52w_calc",
                  "upside_to_52wh", "up_days_5", "daily_ret_5", "daily_volume", "weekly_avg_volume",
                  "pe_ratio", "market_cap_cr", "cap_tag", "mcap_rank_overall", "sector"]
_UNIVERSE_COLS = ["symbol", "company_name", "alerts", "price", "low_52w_calc", "high_52w_calc",
                  "upside_to_52wh", "pct_from_low_52w", "high_all_calc", "low_all_calc",
                  "pct_from_low_all", "up_days_5", "daily_volume", "weekly_avg_volume",
                  "pe_ratio", "market_cap_cr", "cap_tag", "mcap_rank_overall", "industry", "sector"]
_COL_CFG = {
    "company_name": st.column_config.TextColumn("Company"),
    "market_cap_cr": st.column_config.NumberColumn("Mkt Cap (Cr)", format="%.0f"),
    "pe_ratio": st.column_config.NumberColumn("P/E", format="%.1f", help="Price / earnings "
                                              "(screener.in, recomputed on today's price; blank "
                                              "for loss-makers)."),
    "total_mcap_cr": st.column_config.NumberColumn("Sector Mkt Cap (Cr)", format="%.0f"),
    "daily_volume": st.column_config.NumberColumn("Vol (today)", format="%d"),
    "weekly_avg_volume": st.column_config.NumberColumn("Vol (wk avg)", format="%d"),
    "up_days_5": st.column_config.NumberColumn("Up days /5", format="%d"),
    "daily_ret_5": st.column_config.ListColumn("Last 5 daily %"),
    "price": st.column_config.NumberColumn("Price", format="%.2f"),
    "low_52w_calc": st.column_config.NumberColumn("52w low", format="%.2f"),
    "high_52w_calc": st.column_config.NumberColumn("52w high", format="%.2f"),
    "upside_to_52wh": st.column_config.NumberColumn("Upside potential", format="%.2f%%"),
    "pct_from_low": st.column_config.NumberColumn("% above 52w low", format="%.2f%%"),
    "pct_from_low_52w": st.column_config.NumberColumn("% above 52w low", format="%.2f%%"),
    "low_all_calc": st.column_config.NumberColumn("All-time low", format="%.2f"),
    "high_all_calc": st.column_config.NumberColumn("All-time high", format="%.2f"),
    "pct_from_low_all": st.column_config.NumberColumn("% above all-time low", format="%.2f%%"),
    "alerts": st.column_config.TextColumn("Alerts"),
    "n_stocks": st.column_config.NumberColumn("# stocks", format="%d"),
    "near_low_count": st.column_config.NumberColumn("# near low", format="%d"),
}


# taxonomy tiers, coarse -> deep, used by the cascading filter everywhere
_TAX_TIERS = [("macro", "Broad sector"), ("sector", "Sector"),
              ("industry", "Industry"), ("basic_industry", "Industry (deep)")]


def _clear_tax(key):
    """Reset every taxonomy/cap selection for one filter. Bumps the filter's nonce so the
    multiselects are rebuilt under fresh keys and render empty — popping the keys alone leaves
    the frontend-cached pills behind in the browser (effect clears but the tags linger)."""
    st.session_state[f"tax_{key}_nonce"] = st.session_state.get(f"tax_{key}_nonce", 0) + 1


def taxonomy_filter(d, key, with_cap=True):
    """One cascading hierarchy filter, reused on every page. The four taxonomy tiers
    (broad sector › sector › industry › deep industry) mutually constrain each other, so
    picking a deep grain like "Shipping" collapses — and auto-fills — the grains above it to
    its parents. Returns the filtered frame."""
    tiers = [(c, lbl) for c, lbl in _TAX_TIERS if c in d.columns]
    has_cap = with_cap and "cap_tag" in d.columns
    # nonce is baked into every widget key so "Clear filters" can rebuild them empty
    n = st.session_state.get(f"tax_{key}_nonce", 0)
    kcol = lambda c: f"tax_{key}_{c}_{n}"
    kcap = f"tax_{key}_cap_{n}"
    sel = {c: list(st.session_state.get(kcol(c), [])) for c, _ in tiers}
    cap_sel = list(st.session_state.get(kcap, [])) if has_cap else []

    def _apply(exclude=None):
        f = d
        for c, _ in tiers:
            if c != exclude and sel.get(c):
                f = f[f[c].astype(str).isin(sel[c])]
        if has_cap and exclude != "cap_tag" and cap_sel:
            f = f[f["cap_tag"].astype(str).isin(cap_sel)]
        return f

    # auto-fill ancestors: when a deeper tier is chosen and a higher tier is still empty but
    # now constrained to a single value, pre-seed it (must happen before the widgets render).
    for i, (c, _) in enumerate(tiers):
        kc = kcol(c)
        if not st.session_state.get(kc) and any(sel.get(lc) for lc, _ in tiers[i + 1:]):
            vals = sorted(_apply(exclude=c)[c].dropna().astype(str).unique())
            if len(vals) == 1:
                st.session_state[kc] = vals
                sel[c] = vals

    boxes = st.columns(len(tiers) + (1 if has_cap else 0))
    for (c, lbl), box in zip(tiers, boxes):
        opts = sorted(_apply(exclude=c)[c].dropna().astype(str).unique())
        box.multiselect(lbl, opts, key=kcol(c))
    if has_cap:
        capopts = sorted(_apply(exclude="cap_tag")["cap_tag"].dropna().astype(str).unique())
        boxes[-1].multiselect("Cap tier", capopts, key=kcap)

    # listing-age filter: a two-sided window on how long ago a stock listed. Age comes from the
    # first bar of the Yahoo OHLCV history (first_trade_date), so it's exact for recent IPOs.
    #   "Listed within last N" = max age  (younger bound: age <= N)   → set 0 to leave open
    #   "...and more than M ago" = min age (older bound: age >= M)    → set 0 to leave open
    # Both together make a band, e.g. within 2y AND more than 1y ago = listed ~1–2 years back.
    age_min_days = age_max_days = None
    if "listing_age_days" in d.columns:
        a1, a2, a3, a4 = st.columns([1.1, 0.9, 1.1, 0.9])
        max_n = a1.number_input("Listed within last", min_value=0, step=1, key=f"tax_{key}_agen_{n}",
                                help="Younger bound. 0 = no upper limit. Based on the first day "
                                     "Yahoo has prices (= listing date for recent IPOs).")
        max_u = a2.selectbox("unit", ["months", "years"], key=f"tax_{key}_ageu_{n}")
        min_n = a3.number_input("…and more than", min_value=0, step=1, key=f"tax_{key}_agmn_{n}",
                                help="Older bound. 0 = no lower limit. Combine with the left box to "
                                     "get a band, e.g. within 2 years AND more than 1 year ago.")
        min_u = a4.selectbox("unit ", ["months", "years"], key=f"tax_{key}_agmu_{n}")
        if max_n and max_n > 0:
            age_max_days = int(max_n) * (365 if max_u == "years" else 30)
        if min_n and min_n > 0:
            age_min_days = int(min_n) * (365 if min_u == "years" else 30)

    # upside + 52w-high-vs-all-time-high filters (all off at their defaults)
    #   min upside %     → keep stocks whose 52w high is at least this % above today's price
    #   "52w high = ATH" → keep only stocks whose 52w high IS their all-time high
    up_sel = None
    ath_only = False
    if "upside_to_52wh" in d.columns:
        b1, _gap, b2 = st.columns([1.3, 0.25, 1.1], vertical_alignment="bottom")
        up_n = b1.number_input("Min upside to 52w high (%)", min_value=0.0, step=1.0,
                               key=f"tax_{key}_up_{n}",
                               help="Keep stocks whose 52-week high is at least this % above "
                                    "today's price (the room to re-test the high). 0 = off.")
        ath_only = b2.checkbox("52w high = all-time high", key=f"tax_{key}_ath_{n}",
                               help="Only stocks whose 52-week high IS their all-time high — i.e. "
                                    "they set a lifetime peak within the last year.")
        if up_n and up_n > 0:
            up_sel = float(up_n)

    # P/E band — keep stocks whose P/E is above `pe_min` and/or below `pe_max` (0 = that side off).
    # Stocks with no P/E (loss-makers / unscraped) are dropped once either bound is set.
    pe_min = pe_max = None
    if "pe_ratio" in d.columns:
        p1, _pg, p2 = st.columns([1, 0.25, 1], vertical_alignment="bottom")
        pe_lo = p1.number_input("P/E above", min_value=0.0, step=1.0, key=f"tax_{key}_pemin_{n}",
                                help="Keep stocks whose P/E is at least this. 0 = off.")
        pe_hi = p2.number_input("P/E below", min_value=0.0, step=1.0, key=f"tax_{key}_pemax_{n}",
                                help="Keep stocks whose P/E is at most this. 0 = off.")
        if pe_lo and pe_lo > 0:
            pe_min = float(pe_lo)
        if pe_hi and pe_hi > 0:
            pe_max = float(pe_hi)

    out = _apply()
    keep = pd.Series(True, index=out.index)
    if age_max_days is not None or age_min_days is not None:
        age = pd.to_numeric(out["listing_age_days"], errors="coerce")
        keep &= age.notna()
        if age_max_days is not None:
            keep &= age <= age_max_days
        if age_min_days is not None:
            keep &= age >= age_min_days
    if up_sel is not None and "upside_to_52wh" in out.columns:
        keep &= pd.to_numeric(out["upside_to_52wh"], errors="coerce") >= up_sel
    if ath_only and "is_52wh_ath" in out.columns:
        keep &= out["is_52wh_ath"].fillna(False).astype(bool)
    if (pe_min is not None or pe_max is not None) and "pe_ratio" in out.columns:
        pe = pd.to_numeric(out["pe_ratio"], errors="coerce")
        keep &= pe.notna()
        if pe_min is not None:
            keep &= pe >= pe_min
        if pe_max is not None:
            keep &= pe <= pe_max
    out = out[keep]
    active = (any(sel.get(c) for c, _ in tiers) or bool(cap_sel)
              or age_max_days is not None or age_min_days is not None
              or up_sel is not None or bool(ath_only)
              or pe_min is not None or pe_max is not None)
    if active:
        # inferred full path(s)
        paths = ([" › ".join(dict.fromkeys(r)) for r in
                  out[[c for c, _ in tiers]].astype(str).drop_duplicates().itertuples(index=False)]
                 if len(out) else [])
        if 0 < len(paths) <= 6:
            st.caption("Path: " + "   ·   ".join(sorted(set(paths))))
        # reset every selection for this filter (on_click runs before the rerun, the only
        # sanctioned place to clear widget-bound session_state so the widgets rebuild empty).
        st.button("✕ Clear filters", key=f"tax_{key}_clear", on_click=_clear_tax,
                  args=(key,))
    return out


def cat_filter_bar(d, key, cols=("sector", "cap_tag", "industry")):
    """Back-compat shim — the cascading taxonomy filter now does this job everywhere."""
    return taxonomy_filter(d, key)


def clickable_table(stage_df, key, cols, sort_col="market_cap_cr", height=520, on_click=True):
    """Render a selectable st.dataframe; clicking a row opens that stock's detail page."""
    if stage_df is None or stage_df.empty:
        st.info("No stocks match the current filters.")
        return
    d = stage_df.sort_values(sort_col, ascending=False) if sort_col in stage_df.columns else stage_df
    d = d.reset_index(drop=True)
    shown = [c for c in cols if c in d.columns]
    disp = d[shown].copy()
    labels, statekey, bcfg = _int_button(key, d["symbol"].tolist())
    cfg = dict(_COL_CFG)
    if labels is not None:                       # in-row add/remove button, same row order
        disp.insert(0, _WL_COL, labels)
        cfg[_WL_COL] = bcfg
    if on_click:
        hint = (" · use the active watchlist's button to add/remove a stock"
                if labels is not None else "")
        st.caption("👆 Click a row to open its detail page" + hint + ".")
    # bold the Upside-potential column (CSS only — values stay numeric so column_config still
    # formats + sorts them). subset uses the RAW column name; the header label is set in _COL_CFG.
    render = disp
    if "upside_to_52wh" in disp.columns:
        render = disp.style.set_properties(subset=["upside_to_52wh"], **{"font-weight": "bold"})
    ev = st.dataframe(
        render, key=f"{key}_{st.session_state.nonce}",
        on_select="rerun" if on_click else "ignore",
        selection_mode="single-row", width="stretch", hide_index=True,
        height=height, column_config=cfg,
    )
    if not on_click:
        return
    try:
        rows = ev.selection.rows
    except Exception:
        rows = (ev.get("selection", {}) or {}).get("rows", []) if isinstance(ev, dict) else []
    # a watchlist-button click sets its state this run — don't also open the detail page
    if rows and not (statekey and st.session_state.get(statekey)):
        open_detail(str(d.iloc[rows[0]]["symbol"]))


# ============================================================ DETAIL PAGE
def render_detail(symbol):
    hit = df[df["symbol"] == symbol]
    top = st.columns([1, 5])[0]
    if top.button("← Back", width="stretch"):
        close_detail()
    if hit.empty:
        st.error(f"{symbol} not found in the current snapshot.")
        return
    row = hit.iloc[0]

    st.title(f"{symbol}")
    cname = row.get("company_name")
    if cname and str(cname) != symbol:
        st.markdown(f"**{cname}**")
    st.caption(f"{row.get('hierarchy', row.get('sector'))}   ·   as of {row.get('asof')}")
    if row.get("alert_tags") is not None and len(row["alert_tags"]):
        st.warning("Alerts: " + _tags_str(row["alert_tags"]))

    al = _active_list()
    if al:
        in_list = symbol in _watchlists().get(al, [])
        st.button(f"★ Remove from “{al}”" if in_list else f"☆ Add to “{al}”",
                  key=f"wl_{symbol}", type="secondary" if in_list else "primary",
                  on_click=wl_toggle, args=(al, symbol))
    else:
        st.caption("Create a watchlist on the ⭐ Watchlists page to start adding stocks.")

    k1, k2, k3, k4 = st.columns(4)
    k1.metric("Price", f"₹{row['price']:,.2f}")
    k2.metric("Market cap", f"₹{row['market_cap_cr']:,.0f} Cr")
    k3.metric("Cap tag", str(row["cap_tag"]).title())
    up = row.get("up_days_5")
    k4.metric("Up days (of 5)", f"{int(up)}" if pd.notna(up) else "—")

    left, right = st.columns(2)
    with left:
        st.subheader("Momentum — last 5 trading days")
        rets = row.get("daily_ret_5")
        rets = list(rets) if rets is not None else []
        if rets:
            mdf = pd.DataFrame({
                "day": [f"D-{len(rets)-i}" for i in range(len(rets))],
                "move_%": rets,
                "direction": ["🟢 up" if r > 0 else ("🔴 down" if r < 0 else "• flat")
                              for r in rets],
            })
            st.dataframe(mdf, hide_index=True, width="stretch")
            st.caption(f"Rose on **{sum(1 for r in rets if r > 0)} of {len(rets)}** days.")
        else:
            st.info("Not enough price history for a 5-day momentum read.")
        st.write(f"Last 5 closes (adj): {row.get('last5_prices')}")

        st.subheader("Volume")
        dv, wav = row.get("daily_volume"), row.get("weekly_avg_volume")
        st.write(f"Today: **{dv:,.0f}**" if pd.notna(dv) else "Today: —")
        st.write(f"Weekly average: **{wav:,.0f}**" if pd.notna(wav) else "Weekly average: —")
        if pd.notna(dv) and pd.notna(wav) and wav:
            ratio = dv / wav
            st.write(f"Today vs weekly avg: **{ratio:.2f}×** "
                     + ("🔼 above" if ratio > 1 else "🔽 below"))

    with right:
        leaf = row.get("peer_group_name") or row.get("basic_industry") or row.get("sector")
        st.subheader("Valuation & ranking")
        st.write(f"Overall market-cap rank: **#{row.get('mcap_rank_overall')}**")
        st.write(f"Rank within **{leaf}**: **#{row.get('mcap_rank_in_peer')}**  "
                 f"(leader: {row.get('peer_leader')})")
        src = row.get("shares_source")
        st.write(f"Shares outstanding: **{row.get('shares_used'):,.0f}**"
                 + (f"  (source: {src})" if src else "")
                 if pd.notna(row.get("shares_used")) else "Shares: —")
        pe = row.get("pe_ratio")
        st.write(f"P/E ratio: **{pe:.1f}**  _(today's price ÷ screener EPS; EPS refreshes each "
                 "earnings season on re-scrape)_"
                 if pd.notna(pe) else "P/E ratio: —  _(loss-making or not on screener)_")
        ld, age = row.get("listing_date"), row.get("listing_age_days")
        if pd.notna(ld):
            ago = (f"~{age / 365:.1f} yr ago" if pd.notna(age) and age >= 365
                   else f"~{int(age / 30)} mo ago" if pd.notna(age) else "")
            st.write(f"Listing date: **{str(ld)[:10]}**"
                     + (f"  ·  {ago}" if ago else "")
                     + "  _(first day Yahoo has prices)_")

        st.subheader("Hierarchy")
        st.write(row.get("hierarchy", f"{row.get('sector')} › {row.get('industry')}"))

        st.subheader("Price range (split/bonus adjusted)")
        cur = row.get("price")

        def _rng(level, price_v, date_v):
            # % of current price vs this level: + when price is above (lows), - when below (highs)
            if pd.notna(price_v) and pd.notna(cur) and price_v:
                pct = (cur / price_v - 1) * 100
                pct_s = f"{pct:+.1f}%"
            else:
                pct_s = "—"
            return {"Level": level,
                    "Price": f"₹{price_v:,.2f}" if pd.notna(price_v) else "—",
                    "Date": (str(date_v)[:10] if pd.notna(date_v) else "—"),
                    "Current vs": pct_s}

        rows = [
            _rng("52-week high", row.get("high_52w_calc"), row.get("high_52w_date")),
            _rng("52-week low",  row.get("low_52w_calc"),  row.get("low_52w_date")),
            _rng("All-time high", row.get("high_all_calc"), row.get("high_all_date")),
            _rng("All-time low",  row.get("low_all_calc"),  row.get("low_all_date")),
        ]
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
        st.caption(f"“Current vs” = how the current price (₹{cur:,.2f}) sits relative to each "
                   "level: positive = above (e.g. above a low), negative = below (e.g. below a high)."
                   if pd.notna(cur) else "")
        up = row.get("upside_to_52wh")
        if pd.notna(up):
            st.write(f"Upside to 52-week high: **{up:+.2f}%**"
                     + ("  — already at/above its 52w high" if up <= 0 else ""))
        if row.get("is_52wh_ath"):
            st.write("🏔️ Its 52-week high **is** its all-time high (lifetime peak in the last year).")
        else:
            gap = row.get("ath_gap_years")
            if pd.notna(gap) and gap > 0:
                st.write(f"All-time high was set **~{gap:.1f} yr** before the 52-week high.")
        hd = row.get("history_days")
        if pd.notna(hd) and not row.get("full_history", True):
            st.info(f"⚠️ Short history: only {int(hd)} trading days "
                    f"(<{config.MIN_FULL_HISTORY_DAYS}) — levels are since-listing.")

        st.subheader(f"Rivals — {leaf} (by market cap)")
        st.caption("Same deepest-tier peer group · 👆 click a rival to open its page.")
        peer_df = df[df["peer_code"] == row.get("peer_code")] if "peer_code" in df.columns \
            else df.iloc[0:0]
        peer_df = peer_df.sort_values("market_cap_cr", ascending=False).head(15).reset_index(drop=True)
        if not peer_df.empty:
            rivals = (peer_df[["mcap_rank_in_peer", "symbol", "company_name", "price",
                               "low_52w_calc", "high_52w_calc", "upside_to_52wh", "pe_ratio",
                               "market_cap_cr"]]
                      .rename(columns={"mcap_rank_in_peer": "Rank", "symbol": "Symbol",
                                       "company_name": "Company", "price": "Price",
                                       "low_52w_calc": "52w low", "high_52w_calc": "52w high",
                                       "upside_to_52wh": "Upside potential", "pe_ratio": "P/E",
                                       "market_cap_cr": "Mkt Cap (Cr)"}))
            sty = (rivals.style
                   .format({"Price": "₹{:,.2f}", "Mkt Cap (Cr)": "{:,.0f}",
                            "52w low": "₹{:,.2f}", "52w high": "₹{:,.2f}", "P/E": "{:,.1f}",
                            "Upside potential": "{:+.2f}%"}, na_rep="—")
                   .set_properties(subset=["Upside potential"], **{"font-weight": "bold"}))
            ev = st.dataframe(sty, hide_index=True, width="stretch",
                              on_select="rerun", selection_mode="single-row",
                              key=f"rivals_{symbol}_{st.session_state.nonce}")
            try:
                rows = ev.selection.rows
            except Exception:
                rows = (ev.get("selection", {}) or {}).get("rows", []) if isinstance(ev, dict) else []
            if rows:
                tgt = str(peer_df.iloc[rows[0]]["symbol"])
                if tgt != symbol:
                    open_detail(tgt)

    _earnings_section(symbol)


def _earnings_section(symbol):
    """Moneycontrol-style bars of past quarterly / annual EPS, Net Profit, Sales (screener.in)."""
    import altair as alt
    st.divider()
    st.subheader("Earnings history")
    fin = load_financials()
    f = fin[fin["symbol"] == symbol] if not fin.empty else fin
    if f.empty:
        st.info("No earnings history for this stock yet — it fills in when the symbol is "
                "scraped from screener.in (Data refresh → Earnings history → ↻ Retry).")
        return
    c1, c2 = st.columns([1, 2])
    kind = c1.radio("Period", ["Quarterly", "Annual"], horizontal=True, key=f"ek_{symbol}")
    metric = c2.radio("Metric", ["EPS (₹)", "Net Profit (₹ Cr)", "Sales (₹ Cr)"],
                      horizontal=True, key=f"em_{symbol}")
    col = {"EPS (₹)": "eps", "Net Profit (₹ Cr)": "net_profit", "Sales (₹ Cr)": "sales"}[metric]
    d = f[f["kind"] == ("Q" if kind == "Quarterly" else "Y")].copy()
    d["val"] = pd.to_numeric(d[col], errors="coerce")
    ttm = d[d["period"].astype(str).str.upper() == "TTM"]
    d = d[d["period"].astype(str).str.upper() != "TTM"]
    d["_dt"] = pd.to_datetime(d["period"], format="%b %Y", errors="coerce")
    d = d.dropna(subset=["_dt"]).sort_values("_dt")
    if d["val"].notna().sum() == 0:
        st.info(f"screener.in has no {metric} rows for this stock (e.g. banks report no Sales "
                "line in some views).")
        return
    d["sign"] = d["val"].apply(lambda v: "neg" if pd.notna(v) and v < 0 else "pos")
    order = d["period"].tolist()
    chart = (alt.Chart(d).mark_bar()
             .encode(x=alt.X("period:N", sort=order, title=None, axis=alt.Axis(labelAngle=-45)),
                     y=alt.Y("val:Q", title=metric),
                     color=alt.Color("sign:N", legend=None,
                                     scale=alt.Scale(domain=["pos", "neg"],
                                                     range=["#2e7d32", "#c62828"])),
                     tooltip=[alt.Tooltip("period:N", title="Period"),
                              alt.Tooltip("val:Q", title=metric, format=",.2f")])
             .properties(height=280))
    labels = chart.mark_text(dy=-8, fontSize=10).encode(
        text=alt.Text("val:Q", format=",.1f"), color=alt.value("#888"))
    st.altair_chart(chart + labels, width="stretch")

    notes = []
    if kind == "Quarterly" and col == "eps" and len(d) >= 5:
        cur, yago = d["val"].iloc[-1], d["val"].iloc[-5]
        if pd.notna(cur) and pd.notna(yago) and yago > 0:
            notes.append(f"Latest quarter ({d['period'].iloc[-1]}) EPS **₹{cur:,.2f}** vs "
                         f"₹{yago:,.2f} a year earlier ({d['period'].iloc[-5]}): "
                         f"**{(cur / yago - 1) * 100:+.1f}% YoY**")
    if not ttm.empty and pd.notna(pd.to_numeric(ttm[col], errors="coerce").iloc[0]):
        notes.append(f"TTM {metric}: **{float(pd.to_numeric(ttm[col]).iloc[0]):,.2f}**")
    if notes:
        st.markdown(" · ".join(notes))
    last5 = d.tail(5)
    st.dataframe(pd.DataFrame({"Period": last5["period"].tolist(),
                               "EPS (₹)": pd.to_numeric(last5["eps"], errors="coerce").tolist(),
                               "Net Profit (₹ Cr)": pd.to_numeric(last5["net_profit"],
                                                                  errors="coerce").tolist(),
                               "Sales (₹ Cr)": pd.to_numeric(last5["sales"],
                                                             errors="coerce").tolist()}),
                 hide_index=True, width="stretch",
                 column_config={k: st.column_config.NumberColumn(k, format="%,.2f")
                                for k in ("EPS (₹)", "Net Profit (₹ Cr)", "Sales (₹ Cr)")})
    st.caption(f"Last 5 {'quarters' if kind == 'Quarterly' else 'years'} · source screener.in "
               "(consolidated where available) · refreshed when results are declared.")


# ------------------------------------------------------------ pipeline (Screener)
def run_pipeline(d, min_up, lookback, vol_mult, mcap_min):
    s1 = d
    up = pd.to_numeric(d.get("up_days_5"), errors="coerce")
    cmp_ = pd.to_numeric(d.get("days_compared"), errors="coerce")
    s2 = s1[(up >= min_up) & (cmp_ >= lookback)]

    dv = pd.to_numeric(s2.get("daily_volume"), errors="coerce")
    wav = pd.to_numeric(s2.get("weekly_avg_volume"), errors="coerce")
    s3 = s2[dv > wav * vol_mult]

    mc = pd.to_numeric(s3.get("market_cap_cr"), errors="coerce")
    s4 = s3[mc > mcap_min]   # market cap is the final filter
    return [
        ("① Universe", s1),
        (f"② Momentum · up ≥{min_up} of {lookback}", s2),
        ("③ Volume > weekly avg", s3),
        (f"④ Market cap > ₹{mcap_min:,} Cr", s4),
    ]


def page_screener():
    st.title("NSE Momentum Screener — staged pipeline")
    asof = _asof(df)
    st.caption(f"as of {asof} · {len(df):,} equities · "
               f"{df['sector_code'].nunique()} sector groups")
    _freshness_banner(asof)

    with st.sidebar:
        st.header("Pipeline filters")
        # values kept under plain keys so they survive a trip to a stock page (widget state
        # is dropped on runs where the widget isn't drawn)
        ss = st.session_state
        lookback = st.slider("Momentum window (days)", 3, 5, int(ss.get("_scr_lookback", 5)))
        min_up = st.slider("Up on ≥ N of those days", 1, lookback,
                           min(int(ss.get("_scr_minup", 4)), lookback))
        vol_mult = st.slider("Volume vs weekly avg (×)", 0.5, 3.0,
                             float(ss.get("_scr_vol", 1.0)), 0.1)
        mcap_min = st.number_input("Min market cap (₹ Cr)", value=int(ss.get("_scr_mcap", 10000)),
                                   step=1000, min_value=0)
        ss.update(_scr_lookback=lookback, _scr_minup=min_up, _scr_vol=vol_mult, _scr_mcap=mcap_min)

    stages = run_pipeline(df, min_up, lookback, vol_mult, mcap_min)
    counts = [len(s) for _, s in stages]

    tabs = st.tabs(["🔻 Pipeline", "① Universe", "② Momentum", "③ Volume", "④ Market cap"])
    with tabs[0]:
        st.subheader("Screening funnel")
        cols = st.columns(len(stages))
        for i, ((label, _sdf), col) in enumerate(zip(stages, cols)):
            prev = counts[i - 1] if i > 0 else counts[0]
            dropped = (prev - counts[i]) if i > 0 else 0
            col.metric(label, f"{counts[i]:,}",
                       delta=(f"−{dropped:,} dropped" if i > 0 else "start"),
                       delta_color="inverse" if i > 0 else "off")
        st.bar_chart(pd.DataFrame({"stage": [lbl for lbl, _ in stages], "stocks": counts})
                     .set_index("stage"), horizontal=True, height=260)
        kept = counts[-1]
        pct = (kept / counts[0] * 100) if counts[0] else 0
        st.success(f"**{kept:,}** of {counts[0]:,} stocks ({pct:.1f}%) pass all four stages.")
        st.markdown("**Final shortlist**")
        clickable_table(stages[-1][1], key="funnel_result", cols=_MOMENTUM_COLS, height=340)

    stage_cols = [_UNIVERSE_COLS, _MOMENTUM_COLS, _MOMENTUM_COLS, _MOMENTUM_COLS]
    for i in range(4):
        with tabs[i + 1]:
            label, sdf = stages[i]
            prev = counts[i - 1] if i > 0 else counts[0]
            st.subheader(label)
            if i == 0:
                st.caption(f"{counts[0]:,} equities in the universe.")
            else:
                st.caption(f"**{counts[i]:,}** passed · {prev - counts[i]:,} dropped here "
                           f"· from {prev:,} entering.")
            filtered = cat_filter_bar(sdf, key=f"screen{i}")
            if len(filtered) != len(sdf):          # only when a filter actually trims the set
                st.caption(f"🟢 **{len(filtered):,}** match the current filters "
                           f"(from {len(sdf):,}).")
            clickable_table(filtered, key=f"stage{i}", cols=stage_cols[i])


# ------------------------------------------------------------ Sector analysis
_NEARLOW_STYLE = ("background-color:#1a7f37;color:white;font-weight:600;"
                  "text-align:center;border-radius:12px")
# "% below 52w high" = the column to compare against peers: bold white (neutral, not red/green;
# chosen for the dark theme — on a light theme it would be near-invisible).
_FALL_STYLE = {"font-weight": "bold", "color": "white"}


def _pct_below_high(d):
    """How far price sits under its 52-week high, 0..100 (bounded, so it compares linearly
    against peers — unlike upside, which explodes for deep fallers)."""
    p = pd.to_numeric(d.get("price"), errors="coerce")
    h = pd.to_numeric(d.get("high_52w_calc"), errors="coerce")
    return ((1 - p / h.where(h > 0)) * 100).round(2)


def _leader_table(t, key, extra=(), height=None, fall=False):
    """Clickable stock table used by the sector tree and the group page. `t` is already
    selected + ordered and carries a "Rank" column; `extra` = additional (col, label) pairs
    shown before the Alert pill. `fall=True` (Sector page only) shows "% below high" in bold
    before Upside instead of "% above low" + bold Upside. Row-click -> the stock's detail page."""
    t = t.reset_index(drop=True)
    symbols = t["symbol"].tolist()          # display order -> for click mapping
    t["Alert"] = t["near_low"].map(lambda x: "Near 52w low" if x else "")
    cols = (["Rank", "symbol", "company_name", "price", "low_52w_calc", "high_52w_calc",
             *(["pct_below_high", "upside_to_52wh"] if fall
               else ["upside_to_52wh", "pct_from_low"]), "pe_ratio", "market_cap_cr"]
            + [c for c, _ in extra if c in t.columns] + ["Alert"])
    show = (t[cols]
            .rename(columns={"symbol": "Symbol", "company_name": "Company",
                             "pe_ratio": "P/E", "market_cap_cr": "Mkt Cap (Cr)",
                             "price": "Price", "low_52w_calc": "52w low",
                             "high_52w_calc": "52w high", "upside_to_52wh": "Upside potential",
                             "pct_from_low": "% above low", "pct_below_high": "% below high",
                             **dict(extra)}))
    labels, statekey, bcfg = _int_button(key, symbols)
    colcfg = {}
    if labels is not None:
        show.insert(0, _WL_COL, labels)
        colcfg[_WL_COL] = bcfg
    sty = (show.style
           .format({"Mkt Cap (Cr)": "{:,.0f}", "Price": "{:,.2f}", "52w low": "{:,.2f}",
                    "52w high": "{:,.2f}", "Upside potential": "{:+.2f}%", "P/E": "{:,.1f}",
                    "% above low": "{:+.2f}%", "% below high": "{:.2f}%"}, na_rep="—")
           .set_properties(subset=["% below high"] if fall else ["Upside potential"],
                           **(_FALL_STYLE if fall else {"font-weight": "bold"}))
           .map(lambda v: _NEARLOW_STYLE if v == "Near 52w low" else "", subset=["Alert"]))
    kw = {"height": height} if height else {}
    ev = st.dataframe(sty, hide_index=True, width="stretch",
                      on_select="rerun", selection_mode="single-row",
                      column_config=colcfg, key=f"{key}_{st.session_state.nonce}", **kw)
    try:
        rows = ev.selection.rows
    except Exception:
        rows = (ev.get("selection", {}) or {}).get("rows", []) if isinstance(ev, dict) else []
    if rows and not (statekey and st.session_state.get(statekey)):
        open_detail(symbols[rows[0]])


def _render_topn(ind_df, key, topn):
    """Top-N-by-market-cap table for one deepest-tier industry. Rank = the REAL within-peer
    rank (mcap_rank_in_peer, computed once over the whole universe), never a 1..N serial over
    the filtered rows, so a filtered-in #9 is labelled #9, not #1."""
    t = ind_df.sort_values("market_cap_cr", ascending=False).head(topn).copy()
    t["Rank"] = (pd.to_numeric(t.get("mcap_rank_in_peer"), errors="coerce").astype("Int64")
                 if "mcap_rank_in_peer" in t.columns else range(1, len(t) + 1))
    _leader_table(t, key, fall=True)


def open_group(path):
    """Open the all-stocks page for one taxonomy node. `path` = {tier_col: value} from the
    broad sector down to the clicked tier (ancestors included, so repeated names never clash)."""
    st.session_state.group_view = dict(path)


def _close_group():
    st.session_state.group_view = None
    st.session_state["_restore_scroll"] = True
    st.session_state.nonce += 1


def _tier_header(text, depth, path, bkey):
    """Numbered tier heading + a small ↗ button that opens the group's all-stocks page."""
    c1, c2 = st.columns([24, 1], vertical_alignment="center")
    with c1:
        if depth == 0:
            st.header(text)
        elif depth == 1:
            st.subheader(text)
        else:
            st.markdown(f"#### {text}" if depth == 2 else text)
    c2.button(":material/open_in_new:", key=bkey, on_click=open_group, args=(path,),
              help="Open a page with every stock in this group", type="tertiary")


def _render_tier(tree, rows, tiers, prefix, parent_val, counter, path, topn, start=0):
    """Recursively render the numbered classification tree down to the deepest tier, where
    leaders are compared like-with-like (airlines vs airlines, not all of transport). A tier
    whose value just repeats its parent (e.g. macro Services → sector Services) is collapsed so
    the numbering stays tight — 1 Services → 1.1 Transport Services → 1.1.1 Airline → stocks.
    `tree` (only the tier dropdowns applied) decides which headers exist, so an industry whose
    leaders are all filtered out still shows — empty — instead of vanishing; `rows` = the
    stocks that actually get listed. Returns the last sibling number used, so a collapsed
    tier continues its parent's numbering instead of restarting it."""
    col = tiers[0]
    order = (tree.groupby(col)["market_cap_cr"].sum()
             .sort_values(ascending=False, na_position="last").index.tolist())
    n = start
    for val in order:
        g, gr = tree[tree[col] == val], rows[rows[col] == val]
        p = {**path, col: val}
        if val == parent_val and len(tiers) > 1:      # repeated tier -> collapse, keep numbering
            n = _render_tier(g, gr, tiers[1:], prefix, val, counter, p, topn, start=n)
            continue
        n += 1
        num = f"{prefix}{n}"
        depth = num.count(".")
        if len(tiers) == 1:                           # leaf -> the stock leaderboard
            near = int(gr["near_low"].sum())
            _tier_header(f"**{num}. {val}**" + (f"  ·  🟢 {near} near 52w low" if near else ""),
                         3, p, "grpbtn_" + "|".join(map(str, p.values())))
            if gr.empty:
                st.caption(f"— none of the top-{topn} leaders match the filters")
            else:
                _render_topn(gr, key=f"sec5_{counter[0]}", topn=topn)
            counter[0] += 1
        else:
            _tier_header(f"{num}. {val}", depth, p, "grpbtn_" + "|".join(map(str, p.values())))
            _render_tier(g, gr, tiers[1:], f"{num}.", val, counter, p, topn)
    return n


def _near_low(d, band):
    d["price_n"] = pd.to_numeric(d.get("price"), errors="coerce")
    d["low_n"] = pd.to_numeric(d.get("low_52w_calc"), errors="coerce")
    d["pct_from_low"] = ((d["price_n"] / d["low_n"] - 1) * 100).round(2)
    d["pct_below_high"] = _pct_below_high(d)
    d["near_low"] = (d["low_n"].gt(0) & d["price_n"].le(d["low_n"] * (1 + band))
                     & d["price_n"].ge(d["low_n"] * (1 - band)))
    return d


def page_sector():
    st.title("Sector leaders — full hierarchy")
    asof = _asof(df)
    _freshness_banner(asof)

    low_pct = st.slider("“Near 52-week low” band (±%)", 1.0, 20.0,
                        float(st.session_state.get("_low_band", 5.0)), 0.5,
                        help="A stock gets the green tag when its price is within this band "
                             "of its 52-week low.")
    st.session_state["_low_band"] = low_pct      # plain key -> survives the group/detail pages
    t1, t2 = st.columns([1, 3], vertical_alignment="bottom")
    topn = int(t1.number_input("Show top N per industry", 1, 20,
                               int(st.session_state.get("_sec_topn", 5)), 1))
    st.session_state["_sec_topn"] = topn
    strict = t2.checkbox(f"Only the true top-{topn} leaders", value=st.session_state.get(
                             "_sec_strict", True),
                         help="ON: rank the whole industry first, then apply the filters, so a "
                              "filter only hides leaders (the list shrinks). OFF: filter first, "
                              "then show the N biggest that pass, e.g. the 5 biggest small-caps "
                              "per industry; the Rank column still shows each one's real rank.")
    st.session_state["_sec_strict"] = strict

    band = low_pct / 100.0
    rows = _near_low(taxonomy_filter(df.copy(), key="sector"), band)
    # headers come from the tier dropdowns ONLY (not cap/age/P-E/...), so emptied industries stay
    nk = st.session_state.get("tax_sector_nonce", 0)
    tree = df
    for c, _ in _TAX_TIERS:
        v = st.session_state.get(f"tax_sector_{c}_{nk}") or []
        if v and c in tree.columns:
            tree = tree[tree[c].astype(str).isin(v)]
    if strict and "mcap_rank_in_peer" in rows.columns:
        rows = rows[pd.to_numeric(rows["mcap_rank_in_peer"], errors="coerce") <= topn]

    tiers = [c for c in _TIER_COLS if c in df.columns] or ["sector"]
    st.caption(f"Full taxonomy ({' › '.join(c.replace('basic_industry','industry') for c in tiers)}) "
               f"— top-{topn} market-cap leaders at the deepest level, so like compares with like. "
               "🟢 green = near its 52-week low · click any row to open its page · "
               ":material/open_in_new: next to a heading = every stock in that group.")
    if rows.empty:
        st.info(f"No top-{topn} leader matches the current filters — every industry below is "
                "empty.")
    _render_tier(tree, rows, tiers, prefix="", parent_val=None, counter=[0], path={}, topn=topn)


def render_group(path):
    """All stocks in one taxonomy node (any tier), ranked by market cap within that node."""
    top = st.columns([1, 5])[0]
    if top.button("← Back", width="stretch"):
        _close_group()
        st.rerun()
    g = df
    for c, v in path.items():
        if c in g.columns:
            g = g[g[c].astype(str) == str(v)]
    labels = dict(_TAX_TIERS)
    last_col = list(path)[-1]
    name = path[last_col]
    st.title(str(name))
    chain = list(dict.fromkeys(str(v) for v in path.values()))
    st.caption(f"{labels.get(last_col, last_col)}  ·  " + " › ".join(chain)
               + f"   ·   as of {_asof(df)}")
    if g.empty:
        st.warning("No stocks in this group in the current snapshot.")
        return
    band = float(st.session_state.get("_low_band", 5.0)) / 100.0
    g = _near_low(g.copy(), band).sort_values("market_cap_cr", ascending=False,
                                              na_position="last")
    g["Rank"] = range(1, len(g) + 1)
    m1, m2, m3 = st.columns(3)
    m1.metric("Stocks", f"{len(g):,}")
    m2.metric("Total market cap (Cr)", f"{pd.to_numeric(g['market_cap_cr'], errors='coerce').sum():,.0f}")
    m3.metric(f"Near 52w low (±{band*100:g}%)", f"{int(g['near_low'].sum()):,}")
    deepest = last_col == "basic_industry"
    extra = [("cap_tag", "Cap")] + ([] if deepest else [("basic_industry", "Industry (deep)")])
    st.caption("Rank = by market cap within this group"
               + ("" if deepest else " (not the deep-industry rank)")
               + " · click any row to open its page.")
    _leader_table(g, key="grp", extra=extra, height=min(36 * (len(g) + 1) + 4, 720))


# ------------------------------------------------------------ 52-week lows
def page_lows():
    st.title("At 52-week low")
    asof = _asof(df)
    _freshness_banner(asof)

    band_pct = st.slider("“At 52-week low” band (±%)", 0.5, 15.0,
                         float(st.session_state.get("_lows_band", 2.0)), 0.5,
                         help="A stock is flagged when its price is within this % of its "
                              "52-week low (0.5% ≈ sitting right on the low).")
    st.session_state["_lows_band"] = band_pct
    d = taxonomy_filter(df.copy(), key="lows")
    d["price_n"] = pd.to_numeric(d.get("price"), errors="coerce")
    d["low_n"] = pd.to_numeric(d.get("low_52w_calc"), errors="coerce")
    d["pct_from_low"] = ((d["price_n"] / d["low_n"] - 1) * 100).round(2)
    band = band_pct / 100.0
    at_low = d[d["low_n"].gt(0)
               & d["price_n"].le(d["low_n"] * (1 + band))
               & d["price_n"].ge(d["low_n"] * (1 - band))]
    at_low = at_low.sort_values("pct_from_low").reset_index(drop=True)   # closest to low first

    st.caption(f"🟢 **{len(at_low):,}** stocks are within ±{band_pct:g}% of their 52-week low"
               + (f" across {at_low['sector'].nunique()} sectors." if len(at_low) else ".")
               + "  Sorted closest-to-low first · click any row to open its page.")
    if at_low.empty:
        st.info("No stocks are at their 52-week low in this band. Widen the band or clear the "
                "sector filter.")
        return

    t = at_low.copy()
    t["Rank"] = range(1, len(t) + 1)
    t["Status"] = "At 52w low"
    show = (t[["Rank", "symbol", "company_name", "price", "low_52w_calc", "high_52w_calc",
               "upside_to_52wh", "pct_from_low", "pe_ratio", "market_cap_cr", "cap_tag",
               "sector", "Status"]]
            .rename(columns={"symbol": "Symbol", "company_name": "Company", "price": "Price",
                             "low_52w_calc": "52w low", "high_52w_calc": "52w high",
                             "upside_to_52wh": "Upside potential", "pe_ratio": "P/E",
                             "pct_from_low": "% above low", "market_cap_cr": "Mkt Cap (Cr)",
                             "cap_tag": "Cap", "sector": "Sector"}))
    syms = t["symbol"].tolist()
    labels, statekey, bcfg = _int_button("lows", syms)
    colcfg = {}
    if labels is not None:
        show.insert(0, _WL_COL, labels)
        colcfg[_WL_COL] = bcfg
    sty = (show.style
           .format({"Price": "{:,.2f}", "52w low": "{:,.2f}", "52w high": "{:,.2f}",
                    "Upside potential": "{:+.2f}%", "% above low": "{:+.2f}%", "P/E": "{:,.1f}",
                    "Mkt Cap (Cr)": "{:,.0f}"}, na_rep="—")
           .set_properties(subset=["Upside potential"], **{"font-weight": "bold"})
           .map(lambda v: _NEARLOW_STYLE if v == "At 52w low" else "", subset=["Status"]))
    ev = st.dataframe(sty, hide_index=True, width="stretch", height=560,
                      on_select="rerun", selection_mode="single-row",
                      column_config=colcfg,
                      key=f"lows_{st.session_state.nonce}")
    try:
        rows = ev.selection.rows
    except Exception:
        rows = (ev.get("selection", {}) or {}).get("rows", []) if isinstance(ev, dict) else []
    if rows and not (statekey and st.session_state.get(statekey)):
        open_detail(syms[rows[0]])


# ------------------------------------------------------------ Data refresh
_JOB_LABELS = {
    "daily": "Refresh data", "recover": "Retry missing prices", "universe": "Refresh symbol list",
    "recover-events": "Re-check events", "scrape": "Full screener.in re-scrape",
    "recover-sector": "Retry missing / failed", "recover-financials": "Retry missing earnings",
    "retag": "Re-tag snapshot",
}
_JOB_ETA = {"daily": "~2–5 min", "recover": "~1 min", "universe": "~10 s",
            "recover-events": "~1 min", "scrape": "~45–60 min", "recover-sector": "~1 s / stock",
            "recover-financials": "~1 s / stock", "retag": "~5 s"}

# One row per pull operation, in the order 🔄 Refresh data runs them. Nothing is a cron:
# "auto" = runs as a step inside the 🔄 Refresh data button; every row also has its own Retry.
_OPS = [
    {"op": "universe", "title": "Symbol list", "trigger": "auto", "retry": "universe",
     "what": "NSE equity list from Angel One ∩ Upstox — adds new IPOs, drops delistings."},
    {"op": "prices", "title": "Prices", "trigger": "auto", "retry": "recover",
     "what": "Daily OHLCV, full split-adjusted history, from Yahoo Finance (~90 s). On a "
             "holiday/weekend it simply re-fetches the last trading day."},
    {"op": "events", "title": "Corporate events", "trigger": "auto", "retry": "recover-events",
     "what": "Finds stocks with a new listing, split/bonus, demerger, results, or not scraped in "
             "120 days (NSE feeds + Yahoo splits). Only those get re-scraped next."},
    {"op": "scrape", "title": "Fundamentals (screener.in)", "trigger": "auto",
     "retry": "recover-sector",
     "what": "Sector, shares → market cap, EPS → P/E — for the stocks the events step flagged. "
             "screener allows ~1 request/s, so ~1 s per stock."},
    {"op": "earnings", "title": "Earnings history", "trigger": "auto",
     "retry": "recover-financials",
     "what": "Quarterly / annual Sales, Net Profit, EPS for each stock's page — read from the "
             "same screener page, no extra requests."},
]
_STATUS_ICON = {"ok": "✅", "partial": "⚠️", "failed": "❌", "skipped": "⏭️"}


def _load_ops():
    try:
        return json.loads(config.OPS_STATE.read_text()) if config.OPS_STATE.exists() else {}
    except Exception:
        return {}


def _ago(ts):
    t = pd.to_datetime(ts, errors="coerce", utc=True)
    if pd.isna(t):
        return "never"
    s = (pd.Timestamp.now(tz="UTC") - t).total_seconds()
    if s < 90:
        return "just now"
    if s < 3600:
        return f"{int(s // 60)} min ago"
    if s < 86400 * 2:
        return f"{int(s // 3600)} h ago"
    return t.tz_convert("Asia/Kolkata").strftime("%d %b")


def _short(txt, n=110):
    txt = str(txt or "").strip()
    return txt if len(txt) <= n else txt[:n].rsplit(" ", 1)[0] + " …"


def _start(mode):
    ok, m = jobs.start(mode)
    (st.toast if ok else st.error)(("▶️ " if ok else "❌ ") + m)
    st.rerun(scope="app")


def _health(df, rep):
    """Four big numbers: how complete the data is right now."""
    if df is None or df.empty:
        st.info("No data yet — press **🔄 Refresh data**.")
        return
    n = len(df)
    num = lambda c: int(pd.to_numeric(df[c], errors="coerce").notna().sum()) if c in df else 0
    fin = load_financials()
    earn = int(df["symbol"].isin(set(fin["symbol"])).sum()) if not fin.empty else 0
    u = (rep or {}).get("universe", n)
    u = (u.get("total", n) if isinstance(u, dict) else u) or n
    sec = int((df["sector"] != "Unknown").sum()) if "sector" in df else 0
    c = st.columns(4)
    for col, (lbl, k, tot, hint) in zip(c, [
            ("Prices", n, u, "stocks with OHLCV"),
            ("Market cap", num("market_cap_cr"), n, "price × screener shares"),
            ("Sector", sec, n, "screener.in taxonomy"),
            ("Earnings history", earn, n, "fills via a full re-scrape")]):
        col.metric(lbl, f"{k / tot:.0%}" if tot else "—", help=f"{k:,} / {tot:,} {hint}",
                   delta=(f"{tot - k:,} missing" if tot - k else None), delta_color="inverse")


@st.fragment(run_every=4)
def _refresh_live(df, rep):
    """Everything that changes while a job runs: the big button, the overall bar, the step list."""
    s = jobs.state()
    running = s["status"] == "running"
    ops_state = _load_ops()

    # ---- the one button most people need ----
    if running:
        cur = jobs.current_op()
        idx = next((i for i, o in enumerate(_OPS) if o["op"] == cur), None)
        src, pr, _ = jobs.op_view(cur) if cur else (None, None, "")
        mins = (time.time() - s["started"]) / 60
        label = _JOB_LABELS.get(s["mode"], s["mode"])
        if pr and pr[2]:
            frac = min(1.0, pr[1] / pr[2])
            txt = f"**{label}** · {_OPS[idx]['title'] if idx is not None else pr[0]}: " \
                  f"{pr[1]:,}/{pr[2]:,} ({frac:.0%})"
        else:
            frac, txt = 0.0, f"**{label}** · starting…"
        st.progress(frac, text=txt)
        st.caption(f"⏳ {mins:.1f} min so far (usually {_JOB_ETA.get(s['mode'], '?')}). You can "
                   "leave this page — keep the app and computer on.")
    else:
        b, msg = st.columns([1, 3], vertical_alignment="center")
        if b.button("🔄 Refresh data", type="primary", width="stretch", key="run_daily",
                    help="Runs every step below in order (~2–5 min, plus ~1 s per stock with an "
                         "event). Do it once per trading day after 4 pm."):
            _start("daily")
        if s["status"] == "failed":
            msg.error(f"Last job failed: {s['message']} — open the ❌ step below for its log.")
        elif s["status"] == "done":
            msg.success(f"✅ {_JOB_LABELS.get(s['mode'], s['mode'])} finished in "
                        f"{(s['ended'] - s['started']) / 60:.1f} min.")
        else:
            last = (ops_state.get("prices") or {}).get("ended_utc")
            msg.caption(f"Last refresh: **{_ago(last)}** · runs the 5 steps below in order.")

    # ---- the steps, one compact row each; details on demand ----
    st.markdown("##### Steps")
    for o in _OPS:
        last = ops_state.get(o["op"]) or {}
        src, pr, tail = jobs.op_view(o["op"])
        live = src == "live"
        icon = "⏳" if live else _STATUS_ICON.get(last.get("status"), "⚪")
        with st.container(border=True):
            c1, c2, c3 = st.columns([2.2, 5, 1.4], vertical_alignment="center")
            c1.markdown(f"{icon} **{o['title']}**  \n"
                        f"<span style='color:gray;font-size:0.8em'>⏱ auto · "
                        f"{'running' if live else _ago(last.get('ended_utc'))}</span>",
                        unsafe_allow_html=True)
            if live and pr and pr[2]:
                c2.progress(min(1.0, pr[1] / pr[2]), text=f"{pr[1]:,}/{pr[2]:,}")
            else:
                c2.caption(_short(last.get("summary")) if last else "Not run yet.")
            if c3.button("↻ Retry", key=f"retry_{o['op']}", width="stretch", disabled=running,
                         help=f"{_JOB_LABELS[o['retry']]} ({_JOB_ETA[o['retry']]}) — runs only "
                              "this step, only for what's missing or failed."):
                _start(o["retry"])
            with st.expander("Details & log", expanded=(last.get("status") == "failed")):
                st.caption(o["what"])
                if last.get("summary"):
                    st.markdown(f"**Last result:** {last['summary']}")
                if pr and pr[2]:
                    st.progress(min(1.0, pr[1] / pr[2]),
                                text=f"{pr[0]}: {pr[1]:,}/{pr[2]:,} ({pr[1] / pr[2]:.0%})")
                if o["op"] == "events" and last.get("due"):
                    st.dataframe(pd.DataFrame([{"Stock": k, "Why": "; ".join(v)}
                                               for k, v in last["due"].items()]),
                                 hide_index=True, width="stretch", height=200)
                if o["op"] == "prices" and last.get("missing"):
                    st.caption("No Yahoo data (new IPOs Yahoo hasn't added yet, or renamed "
                               "tickers): " + ", ".join(last["missing"][:60]))
                st.code(tail or "(no log yet)", language=None, height=150)

    if s["status"] != "running" and st.session_state.get("_job_was_running"):
        st.session_state["_job_was_running"] = False
        st.cache_data.clear()      # pick up the freshly written snapshot
        st.rerun(scope="app")
    if running:
        st.session_state["_job_was_running"] = True


def page_refresh():
    st.title("Data refresh")
    df, rep = load(), load_report()
    if df is not None and not df.empty:
        st.caption(f"Prices as of **{_asof(df)}** · everything runs on this computer, no "
                   "schedule — press the button once per trading day.")
    _health(df, rep)
    st.write("")
    _refresh_live(df, rep)

    with st.expander("🛠 Advanced"):
        st.markdown("**Full screener.in re-scrape** — re-fetches sector, shares, EPS and earnings "
                    "history for *every* stock (~45–60 min; screener allows ~1 request/s). Only "
                    "needed once to fill earnings history, or if data looks off. Safe to stop — "
                    "it resumes.")
        if st.button("Run full re-scrape", disabled=jobs.state()["status"] == "running",
                     key="run_scrape"):
            _start("scrape")
        st.markdown("---\n**How it works** — shares and EPS only change on events, so instead of "
                    "re-scraping everything on a timer the daily refresh re-scrapes just the "
                    "stocks with an event (backtested: 168/172 past splits/bonuses/demergers "
                    "caught). Steps marked ⏱ auto run inside 🔄 Refresh data; each also has its "
                    "own ↻ Retry. One job at a time. Terminal: `.venv/bin/python run_daily.py "
                    "--mode daily`.")


# ------------------------------------------------------------ Watchlists
def _render_watchlist_table(name, present):
    """One watchlist's stocks, each row with an in-row ✖ Remove button; click a row to open it."""
    d = present.sort_values("market_cap_cr", ascending=False).reset_index(drop=True)
    disp = d[[c for c in _UNIVERSE_COLS if c in d.columns]].copy()
    syms = d["symbol"].tolist()
    lk, sk = f"wlrm_syms_{name}", f"wlrm_click_{name}"
    st.session_state[lk] = syms
    disp.insert(0, "Remove", ["✖ Remove"] * len(syms))
    cfg = {**_COL_CFG, "Remove": st.column_config.ButtonColumn(
        "Remove", width="small", key=sk, help=f"Remove this stock from “{name}”",
        on_click=_wl_remove_click, args=(name, sk, lk))}
    render = disp
    if "upside_to_52wh" in disp.columns:
        render = disp.style.set_properties(subset=["upside_to_52wh"], **{"font-weight": "bold"})
    ev = st.dataframe(render, hide_index=True, width="stretch",
                      height=min(520, 60 + 36 * len(syms)),
                      on_select="rerun", selection_mode="single-row",
                      column_config=cfg, key=f"wlt_{name}_{st.session_state.nonce}")
    try:
        rows = ev.selection.rows
    except Exception:
        rows = (ev.get("selection", {}) or {}).get("rows", []) if isinstance(ev, dict) else []
    if rows and not st.session_state.get(sk):
        open_detail(syms[rows[0]])


def page_watchlists():
    st.title("⭐ Watchlists")
    data = _watchlists()
    st.caption("Named watchlists saved to `data/watchlists.csv` on this computer — make one per "
               "person. Add stocks from any table with the in-row button (it adds to your "
               "**active** list, picked in the sidebar). Changes save instantly to the file.")

    # create a new named list (callback runs pre-render, so it can set the sidebar's active_list)
    with st.form("new_wl", clear_on_submit=True):
        c1, c2 = st.columns([3, 1])
        c1.text_input("New watchlist name", key="new_wl_name",
                      placeholder="e.g. Manav, Dad", label_visibility="collapsed")
        c2.form_submit_button("➕ Add list", width="stretch", on_click=_wl_add_from_form)

    if not data:
        st.info("No watchlists yet. Create one above (e.g. your name and your dad’s).")
        return

    active = _active_list()
    st.caption(f"🎯 Active list: **{active}** — in-row ☆ buttons add here. "
               "Change it in the sidebar (**Active watchlist**).")
    known = set(df["symbol"].astype(str))
    for name in list(data):
        syms = data[name]
        h1, h2 = st.columns([4, 1])
        h1.subheader(f"{'🎯 ' if name == active else ''}{name}  ·  {len(syms)}"
                     + ("  _(active)_" if name == active else ""))
        h2.button("🗑️ Delete list", key=f"wldel_{name}", width="stretch",
                  on_click=wl_delete_list, args=(name,))
        present = df[df["symbol"].isin(syms)]
        if len(present):
            _render_watchlist_table(name, present)
        else:
            st.caption("Empty — set this as the active list (sidebar), then add stocks from the "
                       "Screener / Sector / 52-week-low tables.")
        missing = [s for s in syms if s not in known]
        if missing:
            st.caption("Not in the current snapshot (kept): " + ", ".join(missing))
        st.divider()


# ============================================================ ROUTER
# Streamlit drops a widget's state on any run where that widget isn't drawn, so opening a stock
# or group page used to wipe every page filter. Re-assigning the filter keys each run keeps
# them (the documented multipage pattern). Buttons are skipped: their state can't be set.
for _k in [k for k in st.session_state if isinstance(k, str)
           and ((k.startswith("tax_") and not k.endswith("_clear"))
                or k in ("nav_page", "active_list"))]:
    st.session_state[_k] = st.session_state[_k]

if st.session_state.detail_symbol:
    render_detail(st.session_state.detail_symbol)
    _scroll_keeper("detail", record=False)
    st.stop()
if st.session_state.get("group_view"):
    render_group(st.session_state.group_view)
    _scroll_keeper("group:" + json.dumps(st.session_state.group_view, sort_keys=True))
    st.stop()

with st.sidebar:
    st.markdown("### View")
    page = st.radio("View", ["📊 Screener", "🏢 Sector analysis", "📉 52-week lows",
                             "⭐ Watchlists", "🔄 Data refresh"], label_visibility="collapsed",
                    key="nav_page")   # explicit key -> selection survives every rerun (star clicks)
    _wl_data = _watchlists()
    if _wl_data:
        _names = list(_wl_data)
        # seed the widget's value in session_state BEFORE creating it (the documented pattern) so
        # we never pass an `index` default alongside a key-set value — keeps it warning-free and
        # tolerates a stale/active-deleted name.
        if st.session_state.get("active_list") not in _names:
            st.session_state["active_list"] = _names[0]
        st.selectbox("Active watchlist", _names, key="active_list",
                     help="The in-row ☆ Add buttons add to this list.")
    if st.session_state.get("_wl_error"):
        st.error(st.session_state.pop("_wl_error"))
    st.divider()

if page == "📊 Screener":
    page_screener()
elif page == "🏢 Sector analysis":
    page_sector()
elif page == "📉 52-week lows":
    page_lows()
elif page == "⭐ Watchlists":
    page_watchlists()
else:
    page_refresh()
_scroll_keeper("page:" + page)
