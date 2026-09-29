"""Streamlit dashboard over the daily snapshot — three views (sidebar radio):

  📊 Screener        the staged momentum/volume funnel (universe → near-52w-low shortlist)
  🏢 Sector analysis universe → grouped by sector → top-5 leaders per sector, near-low tagged
  🔄 Data refresh    trigger the GitHub Actions producer (price / retry-missing / fundamentals)
                     and see how much of the universe came through (from data/run_report.json)

Tables use AgGrid: every column header has an inline type-to-filter box (community edition;
the Excel checkbox set-filter is Enterprise/paid), and a multiselect bar above each table lets
you pick categorical values (sector / cap tier / industry) from a list. Click any row to open
that stock's detail page. Prices are split/bonus adjusted (auto_adjust), so no events ledger.

Run:  streamlit run dashboard/app.py
"""
import json
import sys
from pathlib import Path

import pandas as pd
import streamlit as st
from st_aggrid import AgGrid, GridOptionsBuilder

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config

st.set_page_config(page_title="NSE Momentum Screener", layout="wide")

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
            "created_ist": (ist.strftime("%Y-%m-%d %H:%M IST") if ist is not None else ca),
            "created_date_ist": (ist.date() if ist is not None else None),
            "event": w.get("event"), "url": w.get("html_url"),
            "title": w.get("display_title") or w.get("name", "run"),
        })
    return out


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
if "alert_tags" in df.columns:
    df["alerts"] = df["alert_tags"].map(_tags_str)
# Sector › Industry › Basic-industry breadcrumb (the hierarchy the user asked to surface).
if {"sector", "industry", "basic_industry"}.issubset(df.columns):
    df["hierarchy"] = (df["sector"].astype(str) + " › " + df["industry"].astype(str)
                       + " › " + df["basic_industry"].astype(str))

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
_MOMENTUM_COLS = ["symbol", "alerts", "price", "low_52w_calc", "high_52w_calc",
                  "up_days_5", "daily_ret_5", "daily_volume", "weekly_avg_volume",
                  "market_cap_cr", "cap_tag", "sector", "mcap_rank_overall"]
_UNIVERSE_COLS = ["symbol", "alerts", "price", "cap_tag", "market_cap_cr",
                  "mcap_rank_overall", "sector", "industry", "up_days_5",
                  "daily_volume", "weekly_avg_volume", "high_52w_calc", "low_52w_calc"]
_NEARLOW_COLS = ["symbol", "alerts", "price", "low_52w_calc", "pct_from_low",
                 "high_52w_calc", "market_cap_cr", "up_days_5", "daily_volume",
                 "weekly_avg_volume", "cap_tag", "sector"]
_NUMERIC = {"price", "low_52w_calc", "high_52w_calc", "market_cap_cr", "daily_volume",
            "weekly_avg_volume", "weekly_volume", "monthly_volume", "up_days_5",
            "mcap_rank_overall", "mcap_rank_in_sector", "pct_from_low", "n_stocks",
            "total_mcap_cr", "near_low_count"}


def cat_filter_bar(d, key, cols=("sector", "cap_tag", "industry")):
    """Multiselect 'pick from a list' filters (the tick-list experience AgGrid community
    can't do in-header). Returns the filtered frame."""
    avail = [c for c in cols if c in d.columns]
    if not avail:
        return d
    boxes = st.columns(len(avail))
    out = d
    for c, box in zip(avail, boxes):
        opts = sorted(str(x) for x in d[c].dropna().unique())
        sel = box.multiselect(c.replace("_", " ").title(), opts, key=f"flt_{key}_{c}")
        if sel:
            out = out[out[c].astype(str).isin(sel)]
    return out


def _selected_symbol(grid):
    try:
        sel = grid.selected_rows
    except Exception:
        sel = grid.get("selected_rows") if isinstance(grid, dict) else None
    if sel is None:
        return None
    if isinstance(sel, pd.DataFrame):
        return None if sel.empty else str(sel.iloc[0].get("symbol"))
    if isinstance(sel, list) and sel:
        return str(sel[0].get("symbol"))
    return None


def aggrid_table(stage_df, key, cols, sort_col="market_cap_cr", height=480, on_click=True):
    """AgGrid with per-column inline (floating) filters, sort, and single-row select.
    Clicking a row opens that stock's detail page."""
    if stage_df is None or stage_df.empty:
        st.info("No stocks match the current filters.")
        return
    shown = [c for c in cols if c in stage_df.columns]
    d = stage_df[shown]
    if sort_col in shown:
        d = d.sort_values(sort_col, ascending=False)
    d = d.reset_index(drop=True)
    # AgGrid can't hash list/array cells (daily_ret_5 etc.) — render them as text.
    for c in shown:
        if d[c].dtype == object and d[c].map(lambda v: isinstance(v, (list, tuple))
                                             or hasattr(v, "tolist")).any():
            d[c] = d[c].map(lambda v: ", ".join(str(x) for x in v)
                            if isinstance(v, (list, tuple)) or hasattr(v, "tolist") else v)

    gb = GridOptionsBuilder.from_dataframe(d)
    gb.configure_default_column(filter=True, floatingFilter=True, sortable=True,
                                resizable=True, minWidth=110)
    for c in shown:
        gb.configure_column(
            c, filter="agNumberColumnFilter" if c in _NUMERIC else "agTextColumnFilter")
    if on_click:
        gb.configure_selection("single", use_checkbox=False)
    if on_click:
        st.caption("👆 Type in any column header to filter · click a row to open its detail page.")
    else:
        st.caption("👆 Type in any column header to filter.")
    grid = AgGrid(
        d, gridOptions=gb.build(), height=height, theme="streamlit",
        update_on=["selectionChanged"], allow_unsafe_jscode=False,
        fit_columns_on_grid_load=False, key=f"{key}_{st.session_state.nonce}",
    )
    if on_click:
        sym = _selected_symbol(grid)
        if sym and sym != "None":
            open_detail(sym)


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
    st.caption(f"{row.get('hierarchy', row.get('sector'))}   ·   as of {row.get('asof')}")
    if row.get("alert_tags") is not None and len(row["alert_tags"]):
        st.warning("Alerts: " + _tags_str(row["alert_tags"]))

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
        st.subheader("Valuation & ranking")
        st.write(f"Overall market-cap rank: **#{row.get('mcap_rank_overall')}**")
        st.write(f"Rank within sector: **#{row.get('mcap_rank_in_sector')}**  "
                 f"(leader: {row.get('sector_leader')})")
        src = row.get("shares_source")
        st.write(f"Shares outstanding: **{row.get('shares_used'):,.0f}**"
                 + (f"  (source: {src})" if src else "")
                 if pd.notna(row.get("shares_used")) else "Shares: —")

        st.subheader("Hierarchy")
        st.write(row.get("hierarchy", f"{row.get('sector')} › {row.get('industry')}"))

        st.subheader("52-week range (split/bonus adjusted)")
        st.write(f"High: ₹{row.get('high_52w_calc'):,.2f} · "
                 f"Low: ₹{row.get('low_52w_calc'):,.2f}")
        hd = row.get("history_days")
        if pd.notna(hd) and not row.get("full_history", True):
            st.info(f"⚠️ Short history: only {int(hd)} trading days "
                    f"(<{config.MIN_FULL_HISTORY_DAYS}) — 52w low is the since-listing low.")

        st.subheader("Sector rivals (by market cap)")
        peers = row.get("sector_peers_top")
        peer_syms = list(peers) if peers is not None else []
        peer_df = df[df["symbol"].isin(peer_syms)]
        if not peer_df.empty:
            st.dataframe(
                peer_df[["symbol", "market_cap_cr", "mcap_rank_in_sector"]]
                .sort_values("market_cap_cr", ascending=False),
                hide_index=True, width="stretch")


# ------------------------------------------------------------ pipeline (Screener)
def run_pipeline(d, min_up, lookback, vol_mult, mcap_min, low_pct):
    s1 = d
    up = pd.to_numeric(d.get("up_days_5"), errors="coerce")
    cmp_ = pd.to_numeric(d.get("days_compared"), errors="coerce")
    s2 = s1[(up >= min_up) & (cmp_ >= lookback)]

    dv = pd.to_numeric(s2.get("daily_volume"), errors="coerce")
    wav = pd.to_numeric(s2.get("weekly_avg_volume"), errors="coerce")
    s3 = s2[dv > wav * vol_mult]

    mc = pd.to_numeric(s3.get("market_cap_cr"), errors="coerce")
    s4 = s3[mc > mcap_min]

    low = pd.to_numeric(s4.get("low_52w_calc"), errors="coerce")
    price = pd.to_numeric(s4.get("price"), errors="coerce")
    band = low_pct / 100.0
    within = low.gt(0) & price.ge(low * (1 - band)) & price.le(low * (1 + band))
    s5 = s4[within].copy()
    if not s5.empty:
        s5["pct_from_low"] = ((pd.to_numeric(s5["price"], errors="coerce")
                               / pd.to_numeric(s5["low_52w_calc"], errors="coerce")
                               - 1) * 100).round(2)
    return [
        ("① Universe", s1),
        (f"② Momentum · up ≥{min_up} of {lookback}", s2),
        ("③ Volume > weekly avg", s3),
        (f"④ Market cap > ₹{mcap_min:,} Cr", s4),
        (f"⑤ Within ±{low_pct:g}% of 52-week low", s5),
    ]


def page_screener():
    st.title("NSE Momentum Screener — staged pipeline")
    asof = df["asof"].max() if "asof" in df.columns else "?"
    st.caption(f"as of {asof} · {len(df):,} equities · "
               f"{df['sector_code'].nunique()} sector groups")
    _freshness_banner(asof)

    with st.sidebar:
        st.header("Pipeline filters")
        lookback = st.slider("Momentum window (days)", 3, 5, 5)
        min_up = st.slider("Up on ≥ N of those days", 1, lookback, min(4, lookback))
        vol_mult = st.slider("Volume vs weekly avg (×)", 0.5, 3.0, 1.0, 0.1)
        mcap_min = st.number_input("Min market cap (₹ Cr)", value=10000, step=1000, min_value=0)
        low_pct = st.slider("Within ±% of 52-week low", 1.0, 20.0, 5.0, 0.5)

    stages = run_pipeline(df, min_up, lookback, vol_mult, mcap_min, low_pct)
    counts = [len(s) for _, s in stages]

    tabs = st.tabs(["🔻 Pipeline", "① Universe", "② Momentum", "③ Volume", "④ Market cap",
                    "⑤ Near 52w low"])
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
        st.success(f"**{kept:,}** of {counts[0]:,} stocks ({pct:.1f}%) pass all five stages.")
        st.markdown("**Final shortlist**")
        aggrid_table(stages[-1][1], key="funnel_result", cols=_NEARLOW_COLS, height=340)

    stage_cols = [_UNIVERSE_COLS, _MOMENTUM_COLS, _MOMENTUM_COLS, _MOMENTUM_COLS, _NEARLOW_COLS]
    for i in range(5):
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
            aggrid_table(filtered, key=f"stage{i}", cols=stage_cols[i])


# ------------------------------------------------------------ Sector analysis
def page_sector():
    st.title("Sector analysis")
    asof = df["asof"].max() if "asof" in df.columns else "?"
    _freshness_banner(asof)
    low_pct = st.slider("“Near 52-week low” band (±%)", 1.0, 20.0, 5.0, 0.5,
                        help="A leader is tagged 🔻 when its price is within this band of its 52w low.")

    d = df.copy()
    d["price_n"] = pd.to_numeric(d.get("price"), errors="coerce")
    d["low_n"] = pd.to_numeric(d.get("low_52w_calc"), errors="coerce")
    d["pct_from_low"] = ((d["price_n"] / d["low_n"] - 1) * 100).round(2)
    band = low_pct / 100.0
    d["near_low"] = d["low_n"].gt(0) & d["price_n"].le(d["low_n"] * (1 + band)) & \
        d["price_n"].ge(d["low_n"] * (1 - band))
    d["near_low_flag"] = d["near_low"].map(lambda x: "🔻 near 52w low" if x else "")

    # ── Stage 1: universe · Stage 2: sector rollup ────────────────────────────
    n_sectors = d["sector"].nunique()
    m1, m2, m3 = st.columns(3)
    m1.metric("① Universe", f"{len(d):,}")
    m2.metric("② Sectors", f"{n_sectors}")
    m3.metric("Near 52w low", f"{int(d['near_low'].sum()):,}")

    st.subheader("② Sectors — rollup")
    roll = (d.groupby("sector")
            .agg(n_stocks=("symbol", "count"),
                 total_mcap_cr=("market_cap_cr", "sum"),
                 near_low_count=("near_low", "sum"),
                 leader=("sector_leader", "first"))
            .reset_index()
            .sort_values("total_mcap_cr", ascending=False))
    roll["total_mcap_cr"] = roll["total_mcap_cr"].round(0)
    aggrid_table(roll, key="sector_roll",
                 cols=["sector", "n_stocks", "total_mcap_cr", "near_low_count", "leader"],
                 sort_col="total_mcap_cr", height=360, on_click=False)

    # ── Stage 3: top-5 leaders per sector, near-low tagged ────────────────────
    st.subheader("③ Top-5 leaders per sector (by market cap)")
    st.caption("Ranked within each sector; 🔻 tags leaders trading near their 52-week low.")
    top5 = (d.sort_values("market_cap_cr", ascending=False)
            .groupby("sector", group_keys=False).head(5))
    top5 = cat_filter_bar(top5, key="sector_top5", cols=("sector", "cap_tag"))
    aggrid_table(top5, key="sector_top5_tbl",
                 cols=["symbol", "near_low_flag", "sector", "mcap_rank_in_sector",
                       "market_cap_cr", "price", "low_52w_calc", "pct_from_low",
                       "high_52w_calc", "cap_tag", "hierarchy"],
                 sort_col="market_cap_cr", height=420)

    # ── Stage 4: hierarchy drill-down (Sector › Industry › Basic-industry) ────
    st.subheader("④ Hierarchy — Sector › Industry › Basic-industry")
    sector_pick = st.selectbox("Pick a sector to expand its industry hierarchy",
                               sorted(d["sector"].dropna().unique()))
    sub = d[d["sector"] == sector_pick]
    st.caption(f"{len(sub):,} stocks across {sub['industry'].nunique()} industries in "
               f"**{sector_pick}**.")
    for ind, ind_df in sub.groupby("industry"):
        near = int(ind_df["near_low"].sum())
        with st.expander(f"{sector_pick} › {ind}  ·  {len(ind_df)} stocks"
                         + (f"  ·  🔻 {near} near low" if near else "")):
            st.dataframe(
                ind_df.sort_values("market_cap_cr", ascending=False)[
                    ["symbol", "near_low_flag", "market_cap_cr", "price",
                     "low_52w_calc", "pct_from_low", "basic_industry"]],
                hide_index=True, width="stretch")


# ------------------------------------------------------------ Data refresh
def _report_summary(rep):
    if not rep:
        st.info("No run report yet — it appears after the first run of the new producer "
                "commits `data/run_report.json` (trigger a refresh below).")
        return
    u = rep.get("universe", 0) or 1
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
        with st.expander(f"⚠️ {len(miss)} symbols missing (delisted/renamed or dropped) — "
                         "use “Retry missing records”"):
            st.write(", ".join(miss[:400]) + (" …" if len(miss) > 400 else ""))


def page_refresh():
    st.title("Data refresh")
    repo, token, pw = _gh_cfg()
    rep = load_report()

    if not token:
        st.info("🔄 Data auto-refreshes every weekday at **18:00 IST** via GitHub Actions "
                "(runs on GitHub, needs no machine of yours). Manual controls appear here "
                "once a GitHub token is configured in Streamlit secrets — see DEPLOY.md.")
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
    today_ist = pd.Timestamp.now(tz="Asia/Kolkata").date()
    ran_today = any(r["created_date_ist"] == today_ist for r in runs)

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

    if "refresh_msg" in st.session_state:
        lvl, msg = st.session_state.pop("refresh_msg")
        {"success": st.success, "error": st.error}[lvl](msg)

    st.divider()
    # ── Price data ────────────────────────────────────────────────────────────
    st.subheader("Price data (OHLCV)")
    daily_disabled = (not unlocked) or in_progress or ran_today
    b1, b2 = st.columns(2)
    if b1.button("🔄 Refresh price data", width="stretch", disabled=daily_disabled,
                 help="Pull today's OHLCV for the whole universe (fundamentals reused from "
                      "cache). Runs on GitHub Actions; the dashboard auto-updates in ~a few min."):
        ok, m = _trigger_github_refresh(repo, token, "daily")
        st.session_state["refresh_msg"] = ("success" if ok else "error",
                                           ("✅ " if ok else "❌ ") + m)
        st.rerun()
    if ran_today and not in_progress:
        b1.caption("Already refreshed today — use ↻ later or Retry missing.")
    elif in_progress:
        b1.caption("A run is in progress.")

    if b2.button("♻️ Retry missing records", width="stretch",
                 disabled=(not unlocked) or in_progress,
                 help="Re-pull ONLY the symbols missing from the last snapshot and splice "
                      "them in. Use when the report above shows missing symbols."):
        ok, m = _trigger_github_refresh(repo, token, "recover")
        st.session_state["refresh_msg"] = ("success" if ok else "error",
                                           ("✅ " if ok else "❌ ") + m)
        st.rerun()

    st.divider()
    # ── Fundamentals ───────────────────────────────────────────────────────────
    st.subheader("Fundamentals (market cap · shares · sector)")
    st.caption("Slow-changing; cached ~weekly. Only run this when you want to force a full "
               "re-pull — it re-fetches every symbol's fundamentals (~15–20 min).")
    if st.button("🧮 Refresh fundamentals now", disabled=(not unlocked) or in_progress):
        ok, m = _trigger_github_refresh(repo, token, "fundamentals")
        st.session_state["refresh_msg"] = ("success" if ok else "error",
                                           ("✅ " if ok else "❌ ") + m)
        st.rerun()

    st.divider()
    st.subheader("Last run — coverage")
    st.caption("Counts come from the committed run report; they update a few minutes after a "
               "run finishes and the app redeploys (status above is live).")
    _report_summary(rep)


# ============================================================ ROUTER
if st.session_state.detail_symbol:
    render_detail(st.session_state.detail_symbol)
    st.stop()

with st.sidebar:
    st.markdown("### View")
    page = st.radio("View", ["📊 Screener", "🏢 Sector analysis", "🔄 Data refresh"],
                    label_visibility="collapsed")
    st.divider()

if page == "📊 Screener":
    page_screener()
elif page == "🏢 Sector analysis":
    page_sector()
else:
    page_refresh()
