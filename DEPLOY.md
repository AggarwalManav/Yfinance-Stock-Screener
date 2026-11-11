# Deploy — NSE Momentum Screener (v2, Yahoo-sourced)

Fully cloud-deployable. No Mac, no India IP. Free infra only.

```
Streamlit Community Cloud (free)                          GitHub repo (storage only)
─ dashboard + PUBLIC URL                                  data/*.parquet, *.csv
─ refresh buttons run run_daily.py ON THIS SERVER  ──▶    one REST-API commit per job
  (dashboard/jobs.py, one job at a time, password-gated)  ──▶ push redeploys the app
```

**No GitHub Actions, no cron, no GitHub CPU.** Actions was dropped on 2026-11-11 after the account's
Actions got billing-locked. GitHub is now only git storage, written via the REST API (blobs → tree →
commit → ref), the same write path as the watchlist Save. Every refresh is a manual button. A job
dies if the app restarts or redeploys mid-run (that includes a watchlist Save, which redeploys); in
that case nothing gets committed, so just re-press the button.

## One-time setup

### 1. Push this repo to GitHub
```bash
cd ~/nse-screener-v2
git init && git add -A && git commit -m "init: yfinance NSE screener"
gh repo create nse-screener-v2 --private --source . --push   # or create on github.com + push
```
The included data snapshot is committed so the dashboard has data on first deploy.

### 2. Secrets (Streamlit → app → Settings → Secrets)
```toml
gh_token = "github_pat_..."        # fine-grained, this repo only, Contents: Read and write
refresh_password = "..."           # gates the Data-refresh buttons on the public URL
```
Cadence is now on you (nothing is scheduled): **Refresh data** each trading day after close,
**Full shares / market-cap refresh** about weekly, **Full screener.in re-scrape** about monthly.

### 3. Deploy the dashboard (Streamlit Community Cloud)
- share.streamlit.io → sign in with GitHub → **New app**.
- Repo `nse-screener-v2`, branch `main`, main file `dashboard/app.py`, Python **3.12**.
- **Deploy**. It installs `requirements.txt` and serves a public URL — share it with anyone.
- Auto-redeploys on every producer push, so viewers always see the latest snapshot.

## Dashboard views (sidebar radio)
- **📊 Screener** — the staged momentum/volume funnel (unchanged behaviour).
- **🏢 Sector analysis** — the **full numbered taxonomy tree** (broad sector › sector › industry ›
  deep industry), top-5 by market cap at the deepest tier so like compares with like; near-52w-low
  stocks carry a green tag.
- **📉 52-week lows** — stocks sitting on their 52-week low.
- **⭐ Watchlists** — **shared, multi-user** watchlists. A **+ Add list** box creates a named list
  per person (e.g. *Manav*, *Dad*); pick the **active list** in the sidebar and every table's in-row
  button (☆ Add ⇄ ★ In list) adds to it, as does the detail page. Each list renders as its own table
  with per-row **✖ Remove** and a **🗑️ Delete list** button. Edits are **instant in-session**; click
  **💾 Save** to commit them. **Stored in `data/watchlists.csv`, committed to the repo** → persistent
  and **shared with everyone** on the link (not per-browser). Saving commits via the GitHub API, which
  redeploys the app (~1 min) — that's why it's an explicit Save, not auto-commit per click. Needs the
  `gh_token` to have **Contents: write** (see below); without it Save writes the local file only.
  **↻ Reload** discards unsaved edits and re-pulls the shared lists.
  - **Active list:** pick it in the sidebar (**Active watchlist**); it's also shown with a 🎯 marker on
    the page. Every in-row ☆ button and the detail-page star add to *that* list.
  - **Simultaneous editors are safe (symbol-level merge):** Save doesn't overwrite the file with your
    copy. It records your individual edits (add/remove-stock, create/delete-list) and, on Save, re-reads
    the live repo copy and **replays just those edits** onto it. So two people editing at once — even the
    **same** list, even each other's lists — both keep their changes (your +Y and his +Z to "Dad" → both
    land). The only unavoidable conflict is one person adding a stock while the other removes that *exact*
    stock from that *exact* list at the same instant → last-save-wins (harmless). **↻ Reload** throws away
    your unsaved edit log and re-pulls the shared lists.
- **🔄 Data refresh** — trigger the price pull and see coverage counts (below).
- Every view has a **cascading taxonomy filter**: pick any tier and the others constrain to match;
  pick a deep grain (e.g. *Shipping*) and the grains above it auto-fill to its parents.
- Every view also has a **two-sided listing-age filter**: **"Listed within last N"** (younger bound)
  **"…and more than M ago"** (older bound), each a number + months/years; 0 on either side leaves it
  open. Set both to get a band — e.g. within 2 years AND more than 1 year ago = stocks listed ~1–2
  years back (≈ a 2024–2025 cohort). Alongside it: **upside/high filters** — **Min upside to 52w high (%)**
  (keeps stocks whose 52-week high is at least that % above today's price — the room to re-test the high;
  shown as the bold **"Upside potential"** column, beside price) and a **"52w high = all-time high"** checkbox (only stocks at a
  lifetime peak set within the last year). `listing_date` = the first day Yahoo has prices (part of the OHLCV pull,
  **not** `.info`) — exact for recent IPOs; for very old stocks it's "first date Yahoo has data",
  which can post-date the true listing. It's **sticky**: computed once per symbol and carried forward
  on every pull (only new symbols get a fresh value), so it never drifts.
- Sector/industry comes **entirely from screener.in** (India-correct, 4-tier) — no Yahoo, no toggle.
- Tables are native `st.dataframe`; click a row to open a stock's detail page (which shows 52-week
  **and** all-time high/low, % above each low, and clickable same-tier rivals).

## How refresh works
- **Price data — manual.** Dashboard 🔄 **Refresh data** button. It runs on the Streamlit server,
  and only one job runs at a time (every button is disabled while one runs). **Retry missing records** (`recover`) re-pulls
  only the symbols missing from the last snapshot. Buttons appear only when a token is configured
  (below); otherwise the view is a read-only notice.
- **Shares / market cap — Yahoo (`.info`) first, screener.in as fallback.** Manual **Full shares /
  market-cap refresh** button (run it about weekly); result lands in the dashboard's Fundamentals box. Market cap = daily price × shares,
  so it's current every price pull. **Yahoo `.info` has no fundamentals for a large chunk of NSE microcaps**
  (a full fresh pull returns shares for only ~10 of ~126) — not flakiness, a structural gap. For those,
  **screener.in supplies the market cap**: the sector scrape also captures each company's Market Cap +
  Current Price and stores an *implied share count* (cap ÷ price) in `data/screener_sectors.csv`, and
  `build.py` recomputes a daily-fresh cap = today's price × those shares for any symbol Yahoo left blank
  (`shares_source="screener"`). Result: market-cap coverage is ~100%. **Retry missing market caps**
  (`recover-fund`) still re-pulls Yahoo `.info` for the missing symbols (forcing past the 7-day cache);
  the screener fallback then fills whatever Yahoo still can't. The screener caps/shares are refreshed
  by the **Full screener.in re-scrape** button (below); **Retry missing screener records** does
  it on demand for the still-missing symbols.
- **P/E ratio — screener.in, daily-fresh on price.** The sector scrape also captures each company's
  **Stock P/E** and stores an *implied EPS* (scrape price ÷ P/E) in `data/screener_sectors.csv`;
  `build._fill_screener_pe()` recomputes **P/E = today's price ÷ EPS** so it tracks price moves every
  pull (shown as the **"P/E"** column + on the detail page). Caveat: unlike shares (near-static), **EPS
  refreshes each quarter** when results drop — the stored EPS is frozen at scrape time, so re-run
  the stored EPS is refreshed by the **Full screener.in re-scrape** button (run it about monthly,
  and after each results season).
  Need it sooner (e.g. right after a big result)? Hit **Dashboard → Data refresh → ♻️ Retry missing
  screener records**, or run the full scrape manually with `python run_daily.py --mode scrape`.
  Blank (shown as `—`, present in every table + the detail page) for stocks screener reports
  **P/E = 0.00** for (loss-makers / no meaningful earnings) and the few not yet scraped — not a value
  we withhold. Each view also has a **P/E band filter** (**P/E above** / **P/E below**, 0 = that side
  off); setting either bound drops the blank-P/E stocks.
- **Sector/industry — automatic.** The daily price pull scrapes screener.in for any brand-new
  listing; existing classifications are reused from the committed map.
- **Coverage counts** (OHLCV X/2564, market cap, sector, full-history, missing list) come from
  `data/run_report.json`, which the producer commits each run. **Live job status** (elapsed time,
  RAM, log tail) updates every 5 s. The *counts* update once the job commits and the app redeploys.
- The dashboard always shows a green/amber **freshness banner** so viewers know the vintage.

### Enable the in-dashboard refresh buttons
1. **Create a fine-grained PAT** — github.com → Settings → Developer settings → Fine-grained
   tokens → *Generate new token*. Repo access: **only** `Yfinance-Stock-Screener`.
   Permissions: **Contents → Read and write** only (refresh jobs and the ⭐ Watchlists **Save**
   both commit through it). Copy the token.
2. **Add it to Streamlit secrets** — in the Streamlit Cloud app: *Settings → Secrets* → paste:
   ```toml
   gh_token = "github_pat_..."
   # optional — gate the button so a public URL can't be spammed:
   refresh_password = "choose-something"
   # optional — only if you rename/fork the repo:
   # gh_repo = "AggarwalManav/Yfinance-Stock-Screener"
   ```
3. Save → the app reloads with the **🔄 Refresh data now** button (and a password field if set).
- The token lives only in Streamlit secrets (never in git — `.streamlit/secrets.toml` is
  gitignored). Scope is limited to this one repo (Contents), so even if leaked it can't
  touch other repos; Contents write means it *can* commit to this repo (that's how Save works), so
  rotate it if exposed.

## Local dev
```bash
python run_daily.py --limit 200      # quick smoke test (first 200 symbols)
python run_daily.py                  # full 2564-symbol universe
python run_daily.py --refresh-fund   # force a fundamentals re-pull (ignore 7-day TTL)
streamlit run dashboard/app.py       # view locally
```

## Known limitations (honest)
- **Market-cap coverage is ~100%** now that screener.in backfills the microcaps Yahoo `.info` can't
  supply (see refresh section). Residual gaps are only brand-new tickers screener hasn't indexed yet or
  genuine renames/demergers (ZOMATO→ETERNAL) — those still get price/momentum from history and self-heal
  once the ticker resolves + the next screener scrape runs. Screener caps are refreshed by the monthly
  `monthly-screener.yml` scrape; they're point-in-time shares, so the daily cap stays fresh
  (price × shares) but a corporate action (split/bonus) is corrected at the next monthly re-scrape.
- Corporate-actions ledger (`corp_actions.parquet`) + events report are **not produced yet** —
  the dashboard's Events tab degrades cleanly (shows "none recorded"). Splits/bonuses are
  silently price-adjusted (`auto_adjust=True`) but not surfaced as events. Follow-up work.
- Symbol universe (`data/universe.csv`) is a static seed; renames/new listings need a periodic
  refresh of that file.
