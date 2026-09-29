"""Stage 5 — Streamlit dashboard over the daily snapshot.

Run:  streamlit run dashboard/app.py

A staged momentum/volume SCREENING PIPELINE you can visualise stage by stage:

  ① Universe            all currently-listed NSE equities
  ② Momentum            rose on >=4 of the last 5 trading days
  ③ Volume              latest day's volume > its weekly-average volume
  ④ Market cap          market cap > 10,000 Cr
  ⑤ Near 52-week low    price within +-5% of its 52-week low   -> final shortlist

Each stage narrows the previous stage's survivors (a funnel), and each has its own
tab so every step is visible. Click any row in any table to open that stock's full
detail page. A separate tab shows the corporate-actions / events ledger.
"""
import subprocess
import sys
import time
from pathlib import Path

import pandas as pd
import streamlit as st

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


@st.cache_data(ttl=300)
def load_ledger():
    return pd.read_parquet(config.CORP_ACTIONS) if config.CORP_ACTIONS.exists() else None


# --------------------------------------------------------- refresh controls
_LOCK = config.DATA / ".refresh.lock"
_LOCK_STALE_SEC = 45 * 60          # a run never legitimately runs this long


def _pipeline_available():
    """The daily pull only runs where its deps + India-IP access live (the host Mac).
    On the read-only cloud deployment jugaad_data isn't installed, so refresh is hidden."""
    try:
        import jugaad_data  # noqa: F401
        return True
    except Exception:
        return False


def _lock_active():
    if not _LOCK.exists():
        return False
    if time.time() - _LOCK.stat().st_mtime > _LOCK_STALE_SEC:
        _LOCK.unlink(missing_ok=True)   # stale lock from a crashed run -> clear it
        return False
    return True


def _push_to_cloud():
    """After a successful local refresh, push the ~1 MB data files so the shared
    Streamlit Cloud dashboard redeploys. Returns a short status string; never raises."""
    script = config.ROOT / "deploy" / "push_data.sh"
    if not script.exists():
        return ""
    try:
        p = subprocess.run(["bash", str(script)], cwd=str(config.ROOT),
                           capture_output=True, text=True, timeout=180)
    except Exception:
        return "⚠️ Couldn't push to the cloud (viewers update on the next successful push)."
    if p.returncode != 0:
        return "⚠️ Refreshed here, but the push to the cloud failed — check GitHub sign-in."
    return ("Pushed to the shared cloud dashboard." if "pushed fresh data" in p.stdout
            else "No new data to push.")


def _freshness_banner(asof):
    """A calm freshness signal every viewer sees (incl. the read-only cloud): green
    when the snapshot is the latest trading day, amber when the daily update looks
    stale. Business-day aware so weekends don't trigger a false warning."""
    try:
        d = pd.to_datetime(asof).normalize()
    except Exception:
        st.caption(f"Data as of {asof}.")
        return
    today = pd.Timestamp.now().normalize()
    bdays = max(0, len(pd.bdate_range(d, today)) - 1)   # trading days elapsed since asof
    if bdays <= 1:
        st.success(f"✅ Data as of **{d.date()}** — up to date.")
    else:
        st.warning(f"⚠️ Data as of **{d.date()}** — about {bdays} trading days old. "
                   "The daily update may not have run yet. On the shared dashboard it "
                   "refreshes automatically after the host's next daily run.")


def _render_refresh_result():
    """Show the outcome of the last refresh once, after the rerun that reloaded data."""
    res = st.session_state.pop("refresh_result", None)
    if not res:
        return
    level, msg, log = res
    {"success": st.success, "warning": st.warning, "error": st.error}[level](msg)
    if log:
        with st.expander("Run log" if level == "success"
                         else "Technical details (copy this to Claude if it keeps failing)"):
            st.code(log)


def run_refresh(scrape, label):
    """Run run_daily.py as a subprocess, push fresh data to the cloud, then reload.
    Blocks with a spinner (~2 min). A lock file stops two people starting overlapping
    runs. The outcome is stashed in session_state and shown after the reload rerun."""
    if _lock_active():
        st.session_state["refresh_result"] = ("warning",
            "A refresh is already running (maybe started elsewhere). Give it a couple "
            "of minutes, then reload the page.", "")
        return
    _LOCK.write_text(str(time.time()))
    cmd = [sys.executable, "run_daily.py"] + (["--scrape"] if scrape else [])
    proc = None
    try:
        with st.spinner(f"{label} — running… (~2 min; a full scrape can take longer)"):
            proc = subprocess.run(cmd, cwd=str(config.ROOT), capture_output=True,
                                  text=True, timeout=_LOCK_STALE_SEC)
    except Exception as e:
        st.session_state["refresh_result"] = ("error",
            f"Couldn't complete {label}: {e}. Data is unchanged — the dashboard still "
            "shows the last good snapshot.", "")
        return
    finally:
        _LOCK.unlink(missing_ok=True)

    load.clear()
    load_ledger.clear()
    if proc.returncode == 0:
        pushed = _push_to_cloud()
        st.session_state["refresh_result"] = ("success",
            f"✅ {label} complete — data reloaded. {pushed}",
            proc.stdout[-6000:] or "(no output)")
    else:
        st.session_state["refresh_result"] = ("error",
            f"❌ {label} failed (exit {proc.returncode}). The dashboard still shows the "
            "last good snapshot, so nothing is broken.",
            (proc.stdout[-3000:] + "\n--- errors ---\n" + proc.stderr[-3000:]).strip())
    st.rerun()


df = load()
if df is None:
    st.title("NSE Momentum Screener")
    st.warning("No snapshot yet. Run: `python run_daily.py --full`")
    st.stop()

df = df.copy()
if "alert_tags" in df.columns:
    df["alerts"] = df["alert_tags"].map(_tags_str)

# ------------------------------------------------------------------ session
st.session_state.setdefault("detail_symbol", None)
st.session_state.setdefault("nonce", 0)   # bumped on Back -> clears table selections


def open_detail(symbol):
    st.session_state.detail_symbol = symbol
    st.rerun()


def close_detail():
    st.session_state.detail_symbol = None
    st.session_state.nonce += 1           # fresh widget keys => no stale row selection
    st.rerun()


# ------------------------------------------------------------ the pipeline
def run_pipeline(d, min_up, lookback, vol_mult, mcap_min, low_pct):
    """Return the 5 cumulative funnel stages as (label, dataframe) tuples.

    Robust to NaN/short history: pandas comparisons against NaN are False, so
    rows with missing data simply fail a filter rather than crashing. Momentum
    additionally requires a full `lookback` window of day-over-day moves.
    """
    s1 = d
    up = pd.to_numeric(d.get("up_days_5"), errors="coerce")
    cmp_ = pd.to_numeric(d.get("days_compared"), errors="coerce")
    s2 = s1[(up >= min_up) & (cmp_ >= lookback)]

    dv = pd.to_numeric(s2.get("daily_volume"), errors="coerce")
    wav = pd.to_numeric(s2.get("weekly_avg_volume"), errors="coerce")
    s3 = s2[dv > wav * vol_mult]

    mc = pd.to_numeric(s3.get("market_cap_cr"), errors="coerce")
    s4 = s3[mc > mcap_min]

    # ⑤ within ±low_pct% of the 52-week low. low_52w_calc is back-adjusted, so it
    # is in the same (current) price scale as `price` — a fair comparison.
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


# ---------------------------------------------------------- table renderer
_MOMENTUM_COLS = ["symbol", "alerts", "price", "low_52w_calc", "high_52w_calc",
                  "up_days_5", "daily_ret_5", "daily_volume", "weekly_avg_volume",
                  "market_cap_cr", "cap_tag", "sector", "mcap_rank_overall"]
_UNIVERSE_COLS = ["symbol", "alerts", "price", "cap_tag", "market_cap_cr",
                  "mcap_rank_overall", "sector", "industry", "up_days_5",
                  "daily_volume", "weekly_avg_volume", "high_52w_calc", "low_52w_calc"]
_NEARLOW_COLS = ["symbol", "alerts", "price", "low_52w_calc", "pct_from_low",
                 "high_52w_calc", "market_cap_cr", "up_days_5", "daily_volume",
                 "weekly_avg_volume", "cap_tag", "sector"]

_COL_CFG = {
    "market_cap_cr": st.column_config.NumberColumn("Mkt Cap (Cr)", format="%.0f"),
    "daily_volume": st.column_config.NumberColumn("Vol (today)", format="%d"),
    "weekly_avg_volume": st.column_config.NumberColumn("Vol (wk avg)", format="%d"),
    "up_days_5": st.column_config.NumberColumn("Up days /5", format="%d"),
    "daily_ret_5": st.column_config.ListColumn("Last 5 daily %"),
    "price": st.column_config.NumberColumn("Price", format="%.2f"),
    "low_52w_calc": st.column_config.NumberColumn("52w low", format="%.2f"),
    "high_52w_calc": st.column_config.NumberColumn("52w high", format="%.2f"),
    "pct_from_low": st.column_config.NumberColumn("% above 52w low", format="%.2f%%"),
    "alerts": st.column_config.TextColumn("Alerts"),
    "sector_peers_top": st.column_config.ListColumn("Top peers"),
}


def clickable_table(stage_df, key, cols, sort_col="market_cap_cr", height=520):
    """Render a selectable table; clicking a row opens that stock's detail page."""
    if stage_df is None or stage_df.empty:
        st.info("No stocks passed this stage with the current filters.")
        return
    d = stage_df.sort_values(sort_col, ascending=False).reset_index(drop=True)
    shown = [c for c in cols if c in d.columns]
    st.caption("👆 Click any row to open that stock's detail page.")
    ev = st.dataframe(
        d[shown], key=f"{key}_{st.session_state.nonce}",
        on_select="rerun", selection_mode="single-row",
        width="stretch", hide_index=True, height=height,
        column_config=_COL_CFG,
    )
    try:
        rows = ev.selection.rows
    except Exception:
        rows = (ev.get("selection", {}) or {}).get("rows", []) if isinstance(ev, dict) else []
    if rows:
        open_detail(str(d.iloc[rows[0]]["symbol"]))


# ============================================================ DETAIL PAGE
def render_detail(symbol):
    hit = df[df["symbol"] == symbol]
    top = st.columns([1, 5])[0]
    if top.button("← Back to pipeline", width="stretch"):
        close_detail()
    if hit.empty:
        st.error(f"{symbol} not found in the current snapshot.")
        return
    row = hit.iloc[0]

    st.title(f"{symbol}")
    st.caption(f"{row.get('sector')} › {row.get('industry')} › "
               f"{row.get('basic_industry', '')}   ·   as of {row.get('asof')}")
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
        st.caption(f"Weekly total volume: {row.get('weekly_volume'):,.0f} · "
                   f"monthly: {row.get('monthly_volume'):,.0f}"
                   if pd.notna(row.get("weekly_volume")) else "")

    with right:
        st.subheader("Valuation & ranking")
        st.write(f"Overall market-cap rank: **#{row.get('mcap_rank_overall')}**")
        st.write(f"Rank within sector: **#{row.get('mcap_rank_in_sector')}**  "
                 f"(leader: {row.get('sector_leader')})")
        src = row.get("shares_source")
        st.write(f"Shares outstanding: **{row.get('shares_used'):,.0f}**"
                 + (f"  (source: {src})" if src else "")
                 if pd.notna(row.get("shares_used")) else "Shares: —")

        st.subheader("52-week range (split/bonus adjusted)")
        st.write(f"High: ₹{row.get('high_52w_calc'):,.2f} · "
                 f"Low: ₹{row.get('low_52w_calc'):,.2f}")
        st.write(f"Weekly avg price: ₹{row.get('weekly_avg'):,.2f} · "
                 f"Monthly avg price: ₹{row.get('monthly_avg'):,.2f}")
        hd = row.get("history_days")
        if pd.notna(hd) and not row.get("full_history", True):
            st.info(f"⚠️ Short history: only {int(hd)} trading days "
                    f"(<{config.MIN_FULL_HISTORY_DAYS}) — metrics use available data.")

        st.subheader("Sector rivals (by market cap)")
        peers = row.get("sector_peers_top")
        peer_syms = list(peers) if peers is not None else []
        peer_df = df[df["symbol"].isin(peer_syms)]
        if not peer_df.empty:
            st.dataframe(
                peer_df[["symbol", "market_cap_cr", "mcap_rank_in_sector"]]
                .sort_values("market_cap_cr", ascending=False),
                hide_index=True, width="stretch",
                column_config=_COL_CFG,
            )
        if row.get("peer_note"):
            st.caption(row["peer_note"])


# route: detail page takes over the whole screen
if st.session_state.detail_symbol:
    render_detail(st.session_state.detail_symbol)
    st.stop()

# ============================================================ MAIN / TABS
st.title("NSE Momentum Screener — staged pipeline")
asof = df["asof"].max() if "asof" in df.columns else "?"
n_flagged = int((df["event_flag"].fillna("") != "").sum()) if "event_flag" in df.columns else 0
st.caption(f"as of {asof} · {len(df):,} equities · "
           f"{df['sector_code'].nunique()} sector groups · {n_flagged} flagged events")
_freshness_banner(asof)

with st.sidebar:
    st.header("Pipeline filters")
    st.caption("Defaults match the screen spec; adjust to explore.")
    lookback = st.slider("Momentum window (days)", 3, 5, 5)
    min_up = st.slider("Up on ≥ N of those days", 1, lookback, min(4, lookback))
    vol_mult = st.slider("Volume vs weekly avg (×)", 0.5, 3.0, 1.0, 0.1)
    mcap_min = st.number_input("Min market cap (₹ Cr)", value=10000, step=1000, min_value=0)
    low_pct = st.slider("Within ±% of 52-week low", 1.0, 20.0, 5.0, 0.5)
    st.divider()
    st.caption("**Rules, in order**\n\n"
               f"② rose on ≥{min_up} of the last {lookback} days\n\n"
               f"③ today's volume > {vol_mult:g}× its weekly-average volume\n\n"
               f"④ market cap > ₹{mcap_min:,} Cr\n\n"
               f"⑤ price within ±{low_pct:g}% of its 52-week low")

    st.divider()
    st.subheader("Data refresh")
    if not _pipeline_available():
        st.caption("🔒 Read-only view. Refresh runs on the host machine — the NSE data "
                   "source is reachable only from an Indian connection.")
    else:
        locked = _lock_active()
        c1, c2 = st.columns(2)
        daily_clicked = c1.button("🔄 Daily refresh", width="stretch", disabled=locked,
                                  help="Latest trading day + rebuild the snapshot. ~2 min.")
        scrape_clicked = c2.button("🔁 Market re-scrape", width="stretch", disabled=locked,
                                   help="Force a fresh sector/shares scrape (slower). "
                                        "Also runs automatically when corporate-action "
                                        "events — IPOs, splits, bonuses — are detected.")
        st.caption(f"Data as of **{asof}**." + ("  ·  a refresh is running…" if locked else ""))
        if daily_clicked:
            run_refresh(scrape=False, label="Daily refresh")
        if scrape_clicked:
            run_refresh(scrape=True, label="Market re-scrape")
        _render_refresh_result()

stages = run_pipeline(df, min_up, lookback, vol_mult, mcap_min, low_pct)
counts = [len(s) for _, s in stages]

tabs = st.tabs(["🔻 Pipeline", "① Universe", "② Momentum", "③ Volume", "④ Market cap",
                "⑤ Near 52w low", f"🔔 Events ({n_flagged})"])

# ------------------------------------------------- 0: funnel overview
with tabs[0]:
    st.subheader("Screening funnel")
    cols = st.columns(len(stages))
    for i, ((label, sdf), col) in enumerate(zip(stages, cols)):
        prev = counts[i - 1] if i > 0 else counts[0]
        dropped = (prev - counts[i]) if i > 0 else 0
        col.metric(label, f"{counts[i]:,}",
                   delta=(f"−{dropped:,} dropped" if i > 0 else "start"),
                   delta_color="inverse" if i > 0 else "off")
    st.bar_chart(
        pd.DataFrame({"stage": [lbl for lbl, _ in stages], "stocks": counts})
        .set_index("stage"),
        horizontal=True, height=260,
    )
    kept = counts[-1]
    pct = (kept / counts[0] * 100) if counts[0] else 0
    st.success(f"**{kept:,}** of {counts[0]:,} stocks ({pct:.1f}%) pass all five stages.")
    st.caption("Each stage filters the survivors of the one before it. "
               "Open the numbered tabs to see the stocks at each step, or click any "
               "row to drill into a single stock.")
    st.markdown("**Final shortlist**")
    clickable_table(stages[-1][1], key="funnel_result", cols=_NEARLOW_COLS, height=360)

# ------------------------------------------------- 1..5: per-stage tables
_STAGE_COLS = [_UNIVERSE_COLS, _MOMENTUM_COLS, _MOMENTUM_COLS, _MOMENTUM_COLS, _NEARLOW_COLS]
for i in range(5):
    with tabs[i + 1]:
        label, sdf = stages[i]
        prev = counts[i - 1] if i > 0 else counts[0]
        st.subheader(label)
        if i == 0:
            st.caption(f"{counts[0]:,} equities in the universe.")
            insuff = int((pd.to_numeric(df.get("days_compared"), errors="coerce") < 5).sum())
            if insuff:
                st.caption(f"⚠️ {insuff} have <5 days of history and can't clear the "
                           "momentum stage (shown here, excluded downstream).")
        else:
            st.caption(f"**{counts[i]:,}** passed · {prev - counts[i]:,} dropped "
                       f"at this stage · from {prev:,} entering.")
        clickable_table(sdf, key=f"stage{i}", cols=_STAGE_COLS[i])

# ------------------------------------------------- 6: events ledger
with tabs[6]:
    st.subheader("Corporate-actions ledger")
    st.caption("Traceable record of every detected split / bonus / dividend / rights / "
               "IPO / delisting. Splits & bonuses are price back-adjusted only once the "
               "ex-date price jump confirms the ratio (status `applied`).")
    led = load_ledger()
    if led is None or led.empty:
        st.info("No corporate actions recorded yet.")
    else:
        led = led.copy()
        led["ex_date"] = pd.to_datetime(led["ex_date"], errors="coerce").dt.date
        types = st.multiselect("Type", sorted(led["type"].dropna().unique()),
                               default=[t for t in ("split", "bonus", "ipo", "delisted")
                                        if t in set(led["type"])])
        lv = led[led["type"].isin(types)] if types else led
        show = ["symbol", "type", "factor", "ex_date", "status", "price_confirmed",
                "observed_ratio", "detected_on", "raw_subject", "source"]
        show = [c for c in show if c in lv.columns]
        st.dataframe(lv.sort_values("detected_on", ascending=False)[show],
                     width="stretch", height=340, hide_index=True)
        cc = led["type"].value_counts().to_dict()
        st.write("Ledger totals: " + " · ".join(f"**{k}** {v}" for k, v in cc.items()))

    st.subheader("This-run events report")
    if config.EVENTS_REPORT.exists():
        rep = pd.read_csv(config.EVENTS_REPORT)
        st.dataframe(rep, width="stretch", height=260, hide_index=True)
    else:
        st.info("No events_report.csv yet — run `python run_daily.py`.")
