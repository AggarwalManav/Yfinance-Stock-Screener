"""Streamlit dashboard over the daily snapshot — three views (sidebar radio):

  📊 Screener        the staged momentum/volume funnel (universe → market-cap shortlist)
  🏢 Sector analysis universe → grouped by sector → top-5 leaders per sector, near-low tagged
  📉 52-week lows    every stock trading within a ±% band of its 52-week low, closest first
  🔄 Data refresh    trigger the GitHub Actions producer (price / retry-missing / fundamentals)
                     and see how much of the universe came through (from data/run_report.json)

Tables are native st.dataframe with a multiselect filter bar above each one (pick sector /
cap tier / industry from a list). Click any row to open that stock's detail page. Prices are
split/bonus adjusted (auto_adjust), so there is no separate events ledger.

Run:  streamlit run dashboard/app.py
"""
import base64
import json
import re
import sys
from pathlib import Path

import pandas as pd
import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config

st.set_page_config(page_title="NSE Momentum Screener", layout="wide")

# ---------------------------------------------------------- Shared watchlists (repo CSV)
# Watchlists live in data/watchlists.csv (schema: list_name,symbol), committed to the repo so
# they PERSIST and are SHARED with everyone on the link. Edits are instant in-session; the
# ⭐ Watchlists page has an explicit **Save** button that commits the CSV via the GitHub Contents
# API. Saving (not every click) is what triggers a Streamlit redeploy, so editing stays smooth.
WATCHLISTS_CSV = config.SNAPSHOT.parent / "watchlists.csv"
_WL_REPO_PATH = "data/watchlists.csv"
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
    """{list_name: [symbols]} from the committed CSV; {} when absent/unreadable."""
    if not WATCHLISTS_CSV.exists():
        return {}
    try:
        return _watchlists_from_text(WATCHLISTS_CSV.read_text())
    except Exception:
        return {}


def _watchlists():
    """Session working-copy of all watchlists, loaded once from the committed CSV. Edits mutate
    this dict in-session (instant); Save writes it back to the repo."""
    if "watchlists" not in st.session_state:
        st.session_state.watchlists = _read_watchlists_file()
    return st.session_state.watchlists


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


def _wl_ops():
    """Per-session EDIT LOG (not a snapshot): the individual add/remove-symbol and create/delete-list
    actions made since load. Save replays these onto the LIVE repo file, so two people editing even
    the SAME list concurrently both keep their changes (symbol-level merge, not whole-list overwrite)."""
    return st.session_state.setdefault("wl_ops", {"sym": {}, "created": set(), "deleted": set()})


def _record_sym(list_name, sym, op):
    """op = 'add' | 'remove'. Latest action for a (list, symbol) within this session wins."""
    st.session_state.wl_dirty = True
    _wl_ops()["sym"][(list_name, sym)] = op


def _record_create(name):
    st.session_state.wl_dirty = True
    o = _wl_ops()
    o["created"].add(name)
    o["deleted"].discard(name)          # last list-level action wins


def _record_delete(name):
    st.session_state.wl_dirty = True
    o = _wl_ops()
    o["deleted"].add(name)
    o["created"].discard(name)
    for k in [k for k in o["sym"] if k[0] == name]:   # drop this list's pending symbol ops
        o["sym"].pop(k, None)


def _wl_add_from_form():
    """on_click for '+ Add list' — runs before the next render, so setting active_list (the
    sidebar selectbox's key) here is safe."""
    name = str(st.session_state.get("new_wl_name", "")).strip()
    data = _watchlists()
    if name and name not in data:
        data[name] = []
        st.session_state.active_list = name
        _record_create(name)


def wl_delete_list(name):
    data = _watchlists()
    if name in data:
        data.pop(name)
        if st.session_state.get("active_list") == name:
            st.session_state.active_list = next(iter(data), None)
        _record_delete(name)


def wl_toggle(list_name, sym):
    data = _watchlists()
    if list_name in data:
        lst = data[list_name]
        if sym in lst:
            lst.remove(sym); _record_sym(list_name, sym, "remove")
        else:
            lst.append(sym); _record_sym(list_name, sym, "add")


def wl_remove(list_name, sym):
    data = _watchlists()
    if list_name in data and sym in data[list_name]:
        data[list_name].remove(sym)
        _record_sym(list_name, sym, "remove")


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


def _write_local_wl(csv_text):
    WATCHLISTS_CSV.parent.mkdir(parents=True, exist_ok=True)
    WATCHLISTS_CSV.write_text(csv_text)


def _apply_ops(remote, ops):
    """Replay this session's edit log onto the live repo state (symbol-level merge). Add/remove
    apply to individual symbols, so simultaneous edits to the SAME list by two people both stick;
    created lists appear, deleted lists drop. The only true conflict — one person adds a symbol
    while the other removes that exact symbol from that exact list at the same moment — resolves
    last-save-wins, which is unavoidable and harmless."""
    merged = {k: list(v) for k, v in remote.items()}
    for name in ops["created"]:
        if name not in ops["deleted"]:
            merged.setdefault(name, [])
    for (lst, sym), op in ops["sym"].items():
        if lst in ops["deleted"]:
            continue
        cur = merged.setdefault(lst, [])
        if op == "add" and sym not in cur:
            cur.append(sym)
        elif op == "remove" and sym in cur:
            cur.remove(sym)
    for name in ops["deleted"]:
        merged.pop(name, None)
    return merged


def _save_watchlists():
    """Commit the watchlists to the repo via the Contents API by REPLAYING this session's edit log
    (add/remove-symbol, create/delete-list) onto the live repo file — a symbol-level merge, not a
    whole-file overwrite. So two people editing at the same time, even the same list, both keep
    their changes. Returns a human status string."""
    data = _watchlists()
    ops = _wl_ops()
    repo, token, _ = _gh_cfg()

    # No token → can't reach the shared file; write the working copy locally and stop.
    if not token:
        try:
            _write_local_wl(_wl_to_df(data).to_csv(index=False))
        except Exception as e:
            return f"❌ Couldn't write the local CSV: {e}"
        st.session_state.wl_dirty = False
        st.session_state.wl_ops = {"sym": {}, "created": set(), "deleted": set()}
        return ("💾 Saved to the local file only — set a `gh_token` with **Contents: write** in "
                "Streamlit secrets to share it across viewers (see DEPLOY.md).")

    import requests
    url = f"{_GH_API}/repos/{repo}/contents/{_WL_REPO_PATH}"
    # Re-read the LIVE repo file and replay our edits onto it (not a blind overwrite) — this is
    # what makes simultaneous edits (even to the same list) by different people safe.
    try:
        g = requests.get(url, headers=_gh_headers(token), params={"ref": "main"}, timeout=15)
        sha = g.json().get("sha") if g.status_code == 200 else None
        remote = (_watchlists_from_text(base64.b64decode(g.json().get("content", "")).decode())
                  if g.status_code == 200 else {})
    except Exception as e:
        try:
            _write_local_wl(_wl_to_df(data).to_csv(index=False))
            st.session_state.wl_dirty = False
        except Exception:
            pass
        return f"💾 Saved locally, but couldn't reach GitHub to share it: {e}"

    merged = _apply_ops(remote, ops)
    csv_text = _wl_to_df(merged).to_csv(index=False)
    try:
        _write_local_wl(csv_text)
    except Exception as e:
        return f"❌ Couldn't write the local CSV: {e}"
    body = {"message": "data: update watchlists", "branch": "main",
            "content": base64.b64encode(csv_text.encode()).decode()}
    if sha:
        body["sha"] = sha
    try:
        p = requests.put(url, headers=_gh_headers(token), json=body, timeout=20)
    except Exception as e:
        return f"💾 Saved locally, but couldn't reach GitHub to share it: {e}"
    if p.status_code in (200, 201):
        # adopt the merged result as our working copy so the UI shows everyone's latest lists
        st.session_state.watchlists = merged
        if st.session_state.get("active_list") not in merged:
            st.session_state["active_list"] = next(iter(merged), None)
        st.session_state.wl_dirty = False
        st.session_state.wl_ops = {"sym": {}, "created": set(), "deleted": set()}
        return ("✅ Saved & shared — replayed your edits onto the live file and committed. "
                "Everyone sees it after the app redeploys (~1 min).")
    if p.status_code == 409:
        return ("⚠️ Someone else saved at the exact same moment — click **💾 Save** again to "
                "merge in their change (your edits are still here).")
    if p.status_code == 403:
        return ("💾 Saved locally, but the token lacks **Contents: write** (GitHub 403), so it "
                "isn't shared yet. Broaden the gh_token’s permissions — see DEPLOY.md.")
    return f"💾 Saved locally, but GitHub returned {p.status_code}: {p.text[:150]}"


def _wl_save_click():
    st.session_state["_wl_status"] = _save_watchlists()

_BADGE = {"IPO/NEW": "🟢", "SPLIT": "🟣", "BONUS": "🔵", "RIGHTS": "🟠",
          "DIVIDEND": "🟡", "DELISTED": "🔴", "INSUFFICIENT_HISTORY": "⚠️"}


def _tags_str(tags):
    if tags is None or len(tags) == 0:
        return ""
    return " ".join(f"{_BADGE.get(t, '•')} {t}" for t in tags)


@st.cache_data(ttl=300)
def load():
    return pd.read_parquet(config.SNAPSHOT) if config.SNAPSHOT.exists() else None


@st.cache_data(ttl=60)
def load_report():
    """The producer's last-run tally (counts + missing symbols). Absent until the first
    run of the new producer has committed it — callers must handle None."""
    try:
        return json.loads(config.RUN_REPORT.read_text()) if config.RUN_REPORT.exists() else None
    except Exception:
        return None


# --------------------------------------------------------- GitHub-triggered refresh
# The producer runs on GitHub Actions (Yahoo is reachable from any IP — no Mac / India-IP
# dependency). These helpers fire that workflow via the GitHub API and read run status.
# All require a fine-grained PAT with actions:read+write in st.secrets["gh_token"]; without
# it the refresh page is a read-only notice and the rest of the app is unaffected.
_GH_API = "https://api.github.com"
_WORKFLOW = "daily.yml"


def _gh_cfg():
    """(repo, token, password) from st.secrets. Accessing st.secrets raises when no
    secrets.toml exists, so the .get calls live inside the try."""
    default_repo = "AggarwalManav/Yfinance-Stock-Screener"
    try:
        return (st.secrets.get("gh_repo", default_repo),
                st.secrets.get("gh_token"), st.secrets.get("refresh_password"))
    except Exception:
        return default_repo, None, None


def _gh_headers(token):
    return {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28"}


def _trigger_github_refresh(repo, token, mode="daily", ref="main"):
    """POST a workflow_dispatch with the chosen mode. Never raises; returns (ok, message)."""
    import requests
    url = f"{_GH_API}/repos/{repo}/actions/workflows/{_WORKFLOW}/dispatches"
    try:
        r = requests.post(url, json={"ref": ref, "inputs": {"mode": mode}},
                          headers=_gh_headers(token), timeout=15)
    except Exception as e:
        return False, f"Couldn't reach GitHub: {e}"
    if r.status_code == 204:
        return True, f"'{mode}' refresh started on GitHub Actions."
    return False, f"GitHub returned {r.status_code}: {r.text[:200]}"


def _gh_recent_runs(repo, token, n=8):
    """Recent producer runs (newest first) with IST-localised dates. [] on any failure."""
    import requests
    url = f"{_GH_API}/repos/{repo}/actions/runs?per_page={n}"
    try:
        r = requests.get(url, headers=_gh_headers(token), timeout=15)
        if r.status_code != 200:
            return []
        runs = r.json().get("workflow_runs", [])
    except Exception:
        return []
    out = []
    for w in runs:
        ca = w.get("created_at")
        try:
            ist = pd.Timestamp(ca).tz_convert("Asia/Kolkata")
        except Exception:
            ist = None
        out.append({
            "status": w.get("status"), "conclusion": w.get("conclusion"),
            "created_ts": ist,                               # tz-aware IST Timestamp (or None)
            "created_ist": (ist.strftime("%Y-%m-%d %H:%M IST") if ist is not None else ca),
            "created_date_ist": (ist.date() if ist is not None else None),
            "event": w.get("event"), "url": w.get("html_url"),
            "title": w.get("display_title") or w.get("name", "run"),
        })
    return out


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
                   "The daily GitHub Actions run (18:00 IST) may not have run yet, or "
                   "use the Data-refresh view.")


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


def open_detail(symbol):
    st.session_state.detail_symbol = symbol
    st.rerun()


def close_detail():
    st.session_state.detail_symbol = None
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
        paths = (out[[c for c, _ in tiers]].astype(str).drop_duplicates()
                 .apply(lambda r: " › ".join(dict.fromkeys(r)), axis=1).tolist())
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
        st.dataframe(pd.DataFrame(rows), hide_index=True, use_container_width=True)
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
        lookback = st.slider("Momentum window (days)", 3, 5, 5)
        min_up = st.slider("Up on ≥ N of those days", 1, lookback, min(4, lookback))
        vol_mult = st.slider("Volume vs weekly avg (×)", 0.5, 3.0, 1.0, 0.1)
        mcap_min = st.number_input("Min market cap (₹ Cr)", value=10000, step=1000, min_value=0)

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


def _render_top5(ind_df, key):
    """The top-5-by-market-cap table for one industry: rank serial, 52w high/low, a green
    'Near 52w low' pill, and row-click → the stock's detail page."""
    t = ind_df.sort_values("market_cap_cr", ascending=False).head(5).reset_index(drop=True)
    symbols = t["symbol"].tolist()          # display order -> for click mapping
    # Rank = the REAL within-peer-group rank (mcap_rank_in_peer, computed once over the whole
    # universe), NOT a 1..N serial over the filtered rows — otherwise a listing-age/cap filter
    # would relabel a stock that's really #40 in its peer group as "#1". Falls back to a serial
    # only if the stored rank is somehow absent.
    t["Rank"] = (pd.to_numeric(t.get("mcap_rank_in_peer"), errors="coerce").astype("Int64")
                 if "mcap_rank_in_peer" in t.columns else range(1, len(t) + 1))
    t["Alert"] = t["near_low"].map(lambda x: "Near 52w low" if x else "")
    show = (t[["Rank", "symbol", "company_name", "price", "low_52w_calc", "high_52w_calc",
               "upside_to_52wh", "pct_from_low", "pe_ratio", "market_cap_cr", "Alert"]]
            .rename(columns={"symbol": "Symbol", "company_name": "Company",
                             "pe_ratio": "P/E", "market_cap_cr": "Mkt Cap (Cr)",
                             "price": "Price", "low_52w_calc": "52w low",
                             "high_52w_calc": "52w high", "upside_to_52wh": "Upside potential",
                             "pct_from_low": "% above low"}))
    labels, statekey, bcfg = _int_button(key, symbols)
    colcfg = {}
    if labels is not None:
        show.insert(0, _WL_COL, labels)
        colcfg[_WL_COL] = bcfg
    sty = (show.style
           .format({"Mkt Cap (Cr)": "{:,.0f}", "Price": "{:,.2f}", "52w low": "{:,.2f}",
                    "52w high": "{:,.2f}", "Upside potential": "{:+.2f}%", "P/E": "{:,.1f}",
                    "% above low": "{:+.2f}%"}, na_rep="—")
           .set_properties(subset=["Upside potential"], **{"font-weight": "bold"})
           .map(lambda v: _NEARLOW_STYLE if v == "Near 52w low" else "", subset=["Alert"]))
    ev = st.dataframe(sty, hide_index=True, width="stretch",
                      on_select="rerun", selection_mode="single-row",
                      column_config=colcfg,
                      key=f"{key}_{st.session_state.nonce}")
    try:
        rows = ev.selection.rows
    except Exception:
        rows = (ev.get("selection", {}) or {}).get("rows", []) if isinstance(ev, dict) else []
    if rows and not (statekey and st.session_state.get(statekey)):
        open_detail(symbols[rows[0]])


def _render_tier(d, tiers, prefix, parent_val, counter):
    """Recursively render the numbered classification tree down to the deepest tier, where
    leaders are compared like-with-like (airlines vs airlines, not all of transport). A tier
    whose value just repeats its parent (e.g. macro Services → sector Services) is collapsed so
    the numbering stays tight — 1 Services → 1.1 Transport Services → 1.1.1 Airline → stocks."""
    col = tiers[0]
    order = (d.groupby(col)["market_cap_cr"].sum()
             .sort_values(ascending=False, na_position="last").index.tolist())
    n = 0
    for val in order:
        g = d[d[col] == val]
        if val == parent_val and len(tiers) > 1:      # repeated tier -> collapse, keep numbering
            _render_tier(g, tiers[1:], prefix, val, counter)
            continue
        n += 1
        num = f"{prefix}{n}"
        depth = num.count(".")
        if len(tiers) == 1:                           # leaf -> the stock leaderboard
            near = int(g["near_low"].sum())
            st.markdown(f"**{num}. {val}**" + (f"  ·  🟢 {near} near 52w low" if near else ""))
            _render_top5(g, key=f"sec5_{counter[0]}")
            counter[0] += 1
        else:
            head = f"{num}. {val}"
            (st.header if depth == 0 else st.subheader if depth == 1
             else lambda x: st.markdown(f"#### {x}"))(head)
            _render_tier(g, tiers[1:], prefix=f"{num}.", parent_val=val, counter=counter)


def page_sector():
    st.title("Sector leaders — full hierarchy")
    asof = _asof(df)
    _freshness_banner(asof)

    low_pct = st.slider("“Near 52-week low” band (±%)", 1.0, 20.0, 5.0, 0.5,
                        help="A stock gets the green tag when its price is within this band "
                             "of its 52-week low.")
    d = taxonomy_filter(df.copy(), key="sector")
    d["price_n"] = pd.to_numeric(d.get("price"), errors="coerce")
    d["low_n"] = pd.to_numeric(d.get("low_52w_calc"), errors="coerce")
    d["pct_from_low"] = ((d["price_n"] / d["low_n"] - 1) * 100).round(2)
    band = low_pct / 100.0
    d["near_low"] = (d["low_n"].gt(0) & d["price_n"].le(d["low_n"] * (1 + band))
                     & d["price_n"].ge(d["low_n"] * (1 - band)))

    tiers = [c for c in _TIER_COLS if c in d.columns] or ["sector"]
    st.caption(f"Full taxonomy ({' › '.join(c.replace('basic_industry','industry') for c in tiers)}) "
               "— top-5 market-cap leaders at the deepest level, so like compares with like. "
               "🟢 green = near its 52-week low · click any row to open its page.")
    _render_tier(d, tiers, prefix="", parent_val=None, counter=[0])


# ------------------------------------------------------------ 52-week lows
def page_lows():
    st.title("At 52-week low")
    asof = _asof(df)
    _freshness_banner(asof)

    band_pct = st.slider("“At 52-week low” band (±%)", 0.5, 15.0, 2.0, 0.5,
                         help="A stock is flagged when its price is within this % of its "
                              "52-week low (0.5% ≈ sitting right on the low).")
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
def _report_summary(rep):
    if not rep:
        st.info("No run report yet — it appears after the first run of the new producer "
                "commits `data/run_report.json` (trigger a refresh below).")
        return
    u = rep.get("universe", 0)
    u = (u.get("total", 0) if isinstance(u, dict) else u) or 1   # tolerate legacy dict-typed field
    st.caption(f"Last **{rep.get('mode')}** run · generated {rep.get('generated_at_utc')} "
               f"· data as of {rep.get('asof')} · took {rep.get('duration_min')} min.")
    c = st.columns(4)
    c[0].metric("OHLCV retrieved", f"{rep.get('history_retrieved',0):,}/{u:,}")
    c[1].metric("Market cap", f"{rep.get('market_cap_present',0):,}/{u:,}")
    c[2].metric("Sector", f"{rep.get('sector_present',0):,}/{u:,}")
    c[3].metric("Full 52w history", f"{rep.get('full_history',0):,}/{u:,}")
    tiers = rep.get("cap_tiers", {})
    st.caption(f"Cap tiers — large {tiers.get('large',0)} · mid {tiers.get('mid',0)} "
               f"· small {tiers.get('small',0)}")
    miss = rep.get("missing_symbols", [])
    if miss:
        with st.expander(f"⚠️ {len(miss)} symbols with no Yahoo data — recent IPOs Yahoo "
                         "hasn't backfilled yet, or renamed/delisted tickers"):
            st.caption("yfinance reports “may be delisted” for anything it has no history "
                       "for — that includes brand-new listings. “Retry missing records” "
                       "re-attempts them; new listings resolve once Yahoo adds coverage.")
            st.write(", ".join(miss[:400]) + (" …" if len(miss) > 400 else ""))


def _push_log(key, line):
    st.session_state.setdefault(key, [])
    ts = pd.Timestamp.now(tz="Asia/Kolkata").strftime("%H:%M:%S")
    st.session_state[key].append(f"[{ts} IST] {line}")


def _notif_box(key, label):
    """A per-section message box that fills on button presses (and with each finished run's
    result), plus a Clear button."""
    log = st.session_state.get(key, [])
    st.text_area(label, value=("\n".join(log) if log else "(no messages yet — press a button)"),
                 height=130, disabled=True, key=f"ta_{key}")
    if st.button("Clear messages", key=f"clr_{key}"):
        st.session_state[key] = []
        st.rerun()


def _log_completed_run(rep):
    """When a finished run's report first becomes visible, drop its result summary into the
    matching section's box (once per report, keyed by timestamp)."""
    if not rep or not rep.get("summary"):
        return
    ts = rep.get("generated_at_utc")
    if st.session_state.get("last_report_ts") == ts:
        return
    st.session_state["last_report_ts"] = ts
    target = _log_target(rep.get("mode"))
    _push_log(target, "✅ Result — " + rep["summary"])


def _log_target(mode):
    """Which Data-refresh message box a run's result belongs in, by mode."""
    if mode in ("scrape", "recover-sector"):
        return "log_sector"
    if mode in ("fundamentals", "recover-fund"):
        return "log_fund"
    return "log_price"


def page_refresh():
    st.title("Data refresh")
    repo, token, pw = _gh_cfg()
    rep = load_report()

    with st.expander("ℹ️ How the data refreshes"):
        st.markdown(
            "- **Refresh data (manual)** → pulls the latest OHLCV for the whole universe and "
            "everything derived from it (momentum, 52-week + all-time high/low). It also "
            "**refreshes the universe** (Angel One + Upstox lists) so new IPOs are added / "
            "delistings removed, **scrapes screener.in for any brand-new listings'** sector, and "
            "tops up shares for symbols older than 7 days. Fast (~5–10 min).\n"
            "- **Retry missing records** → re-pulls only the symbols with no OHLCV in the last "
            "snapshot (absent rows).\n"
            "- **Retry missing market caps** → re-pulls Yahoo `.info` for only the symbols missing "
            "shares/market cap (bypasses the 7-day cache). Use after a Saturday run leaves gaps.\n"
            "- **Shares / market cap** → refreshed for the *whole* universe **automatically every "
            "Saturday** (a slow ~15–20 min Yahoo `.info` pull, kept off the daily path) — **from "
            "Yahoo, not screener.in**. Shares change only on corp actions, so weekly is plenty.\n"
            "- **Sector / industry · P/E** → from screener.in, re-scraped for the *whole* universe "
            "**automatically on the 1st of each month**. P/E stays price-fresh daily (price ÷ stored "
            "EPS); the monthly scrape refreshes the EPS itself (it only moves at earnings), plus "
            "shares and reclassifications.\n"
            "- **Retry missing screener records** → re-scrapes only the symbols with no sector / "
            "market cap / P/E yet (don't wait for the monthly run).")

    if not token:
        st.info("🔄 **Price data** refreshes manually here (needs a GitHub token in Streamlit "
                "secrets — see DEPLOY.md). **Shares / market cap** refresh automatically every "
                "**Saturday 08:00 IST** via GitHub Actions, no machine of yours needed.")
        _report_summary(rep)
        return

    # optional password gate so a public URL can't spam the workflow
    unlocked = True
    if pw:
        unlocked = (st.text_input("Refresh password", type="password") == pw)
        if not unlocked:
            st.caption("Enter the refresh password to enable the buttons.")

    runs = _gh_recent_runs(repo, token)
    in_progress = any(r["status"] in ("queued", "in_progress") for r in runs)
    # cooldown: block another run until COOLDOWN_MIN minutes after the last run started,
    # so rapid re-clicks can't hammer Yahoo into rate-limiting us.
    COOLDOWN_MIN = 10
    now_ist = pd.Timestamp.now(tz="Asia/Kolkata")
    last_ts = next((r["created_ts"] for r in runs if r["created_ts"] is not None), None)
    mins_since = ((now_ist - last_ts).total_seconds() / 60) if last_ts is not None else 1e9
    cooling = mins_since < COOLDOWN_MIN
    cool_left = max(0, int(round(COOLDOWN_MIN - mins_since))) if cooling else 0

    # live status
    top = st.columns([4, 1])
    with top[0]:
        if runs:
            r0 = runs[0]
            if r0["status"] != "completed":
                st.info(f"⏳ A refresh is **{r0['status'].replace('_',' ')}** "
                        f"(started {r0['created_ist']}). Click ↻ to update this view.")
            elif r0["conclusion"] == "success":
                st.success(f"✅ Last run succeeded · {r0['created_ist']}.")
            else:
                st.error(f"❌ Last run **{r0['conclusion']}** · {r0['created_ist']}.")
        else:
            st.caption("No recent runs found (or status unavailable).")
    if top[1].button("↻ Check status", width="stretch"):
        st.rerun()

    _log_completed_run(rep)   # drop each finished run's result into the right box, once

    def _fire(mode, label):
        ok, m = _trigger_github_refresh(repo, token, mode)
        tgt = _log_target(mode)
        _push_log(tgt, (f"▶️ Triggered {label}. " + m + " Results appear here when the run "
                        "finishes (~a few min).") if ok else f"❌ {label} failed. {m}")
        st.rerun()

    st.divider()
    # ── Price data ────────────────────────────────────────────────────────────
    st.subheader("Price data (OHLCV)")
    daily_disabled = (not unlocked) or in_progress or cooling
    b1, b2 = st.columns(2)
    if b1.button("🔄 Refresh data", width="stretch", disabled=daily_disabled,
                 help="Pull the latest OHLCV for the whole universe, refresh the universe, scrape "
                      "sectors for any new listings, and top up shares older than 7 days. Runs on "
                      "GitHub Actions; the dashboard auto-updates in ~a few min. "
                      f"Rate-limited to one run per {COOLDOWN_MIN} min."):
        _fire("daily", "Refresh data")
    if in_progress:
        b1.caption("A run is in progress.")
    elif cooling:
        b1.caption(f"⏳ Cooling down — re-runnable in ~{cool_left} min "
                   "(limit: one run per 10 min to avoid Yahoo rate-limits).")
    else:
        b1.caption("Ready — pulls the latest available Yahoo data (EOD after close; "
                   "delayed intraday during market hours).")
    if b2.button("♻️ Retry missing records", width="stretch",
                 disabled=(not unlocked) or in_progress or cooling,
                 help="Re-pull ONLY the symbols missing from the last snapshot and splice "
                      "them in. Use when the report below shows missing symbols."):
        _fire("recover", "Retry missing records")
    _notif_box("log_price", "Price-data messages")

    st.divider()
    # ── Fundamentals (automatic Saturday job + manual retry-missing) ─────────────
    st.subheader("Fundamentals (market cap · shares)")
    u_f = rep.get("universe", 0) if rep else 0
    u_f = (u_f.get("total", 0) if isinstance(u_f, dict) else u_f) or 0
    mc_missing = max(0, u_f - rep.get("market_cap_present", 0)) if rep else 0
    st.caption("🗓️ Refreshes **automatically every Saturday (08:00 IST)** for the whole universe "
               "(a slow Yahoo `.info` pull). **Shares/market cap are Yahoo-first with a screener.in "
               "fallback**: Yahoo has no fundamentals for a chunk of NSE microcaps, so for those the "
               "cap comes from screener.in (implied shares × today's price; `shares_source=screener`). "
               "The button below re-pulls Yahoo `.info` for the still-missing symbols; the screener "
               "fallback then covers whatever Yahoo can't.")
    if mc_missing:
        st.warning(f"⚠️ {mc_missing} symbol(s) currently have no market cap — retry below "
                   "(and the screener fallback will cover any Yahoo can't supply).")
    if st.button(f"♻️ Retry missing market caps{f' ({mc_missing})' if mc_missing else ''}",
                 width="stretch",
                 disabled=(not unlocked) or in_progress or cooling or not mc_missing,
                 help="Re-pull Yahoo .info for ONLY the symbols missing shares/market cap and "
                      "splice them in (bypasses the 7-day cache that would otherwise re-skip "
                      "them). Runs on GitHub Actions; the dashboard auto-updates in ~a few min."):
        _fire("recover-fund", "Retry missing market caps")
    _notif_box("log_fund", "Fundamentals messages (auto Saturday · manual retry)")

    st.divider()
    # ── Sector / P/E (screener.in: auto monthly full re-scrape + manual retry-missing) ──────
    st.subheader("Sector · P/E (screener.in)")
    sec_missing = max(0, u_f - rep.get("sector_present", 0)) if rep else 0
    st.caption("🗓️ The sector/industry map, the microcap market-cap fallback **and P/E** all come "
               "from screener.in. **P/E = today's price ÷ stored EPS**, so the price half is fresh on "
               "every daily pull — but EPS only moves at earnings (≈quarterly), so the whole map is "
               "**re-scraped automatically on the 1st of each month** (a ~45–50 min full pull; catches "
               "every results season and refreshes shares + reclassifications too). The button below "
               "re-scrapes ONLY the symbols screener is missing or hasn't given a P/E yet.")
    if sec_missing:
        st.warning(f"⚠️ {sec_missing} symbol(s) have no screener classification yet — retry below.")
    if st.button(f"♻️ Retry missing screener records{f' ({sec_missing})' if sec_missing else ''}",
                 width="stretch",
                 disabled=(not unlocked) or in_progress or cooling,
                 help="Re-scrape screener.in for ONLY the symbols it's missing/incomplete for "
                      "(no sector, no market cap, or no P/E yet) and retag the snapshot. Runs on "
                      "GitHub Actions; the dashboard auto-updates in ~a few min."):
        _fire("recover-sector", "Retry missing screener records")
    _notif_box("log_sector", "Sector / P/E messages (auto monthly · manual retry)")

    st.divider()
    st.subheader("Last run — coverage")
    st.caption("Counts come from the committed run report; they update a few minutes after a "
               "run finishes and the app redeploys (status above is live).")
    _report_summary(rep)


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
    _, token, _ = _gh_cfg()
    st.caption("Named watchlists saved to the repo, so they **persist and are shared** with "
               "everyone on the link — make one per person. Add stocks from any table with the "
               "in-row button (it adds to your **active** list, picked in the sidebar). Edits are "
               "instant; click **💾 Save** to commit them for everyone.")

    # create a new named list (callback runs pre-render, so it can set the sidebar's active_list)
    with st.form("new_wl", clear_on_submit=True):
        c1, c2 = st.columns([3, 1])
        c1.text_input("New watchlist name", key="new_wl_name",
                      placeholder="e.g. Manav, Dad", label_visibility="collapsed")
        c2.form_submit_button("➕ Add list", width="stretch", on_click=_wl_add_from_form)

    # save / reload bar
    dirty = st.session_state.get("wl_dirty", False)
    s1, s2, s3 = st.columns([1, 1, 3])
    s1.button("💾 Save", type="primary" if dirty else "secondary", width="stretch",
              disabled=not dirty, on_click=_wl_save_click,
              help="Commit all watchlists to the repo so every viewer sees them.")
    if s2.button("↻ Reload", width="stretch",
                 help="Discard unsaved edits and reload the shared lists from the repo."):
        for k in ("watchlists", "wl_dirty", "wl_ops"):
            st.session_state.pop(k, None)
        st.session_state["_wl_status"] = "↻ Reloaded the shared lists from the repo."
        st.rerun()
    if st.session_state.get("_wl_status"):
        s3.caption(st.session_state["_wl_status"])
    if dirty:
        st.caption("● Unsaved changes — click **💾 Save** to share them.")
    if not token:
        st.caption("⚠️ No `gh_token` set — **Save** writes the local file only (not shared). "
                   "See DEPLOY.md to enable sharing.")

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
if st.session_state.detail_symbol:
    render_detail(st.session_state.detail_symbol)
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
