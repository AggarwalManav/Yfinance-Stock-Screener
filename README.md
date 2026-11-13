# NSE Momentum Screener — runs entirely on your computer

No cloud, no GitHub account, no Streamlit Cloud, no API keys, no secrets. Clone and run.
The only network calls are to the public data sources (Yahoo Finance prices, screener.in
pages, Angel One / Upstox public instrument lists) when you press a refresh button.

## Setup (one time, ~2 min)
Needs **Python 3.11+** (python.org installer; on Windows tick *"Add python.exe to PATH"*) and git.

```bash
git clone https://github.com/AggarwalManav/Yfinance-Stock-Screener.git
cd Yfinance-Stock-Screener
./start.sh          # macOS / Linux
start.bat           # Windows (or double-click it)
```
First run creates `.venv/` and installs `requirements.txt`; later runs just launch.
The dashboard opens at **http://localhost:8501** (`PORT=8502 ./start.sh` to change).
Stop with Ctrl+C (or close the window on Windows).

## If a refresh fails with an SSL / certificate error
Usually antivirus (Kaspersky, Avast, ESET, Quick Heal…) or an office network inspecting HTTPS, or
an ISP/DNS filter blocking a site. The app already trusts your computer's own certificate store
(`truststore`), which fixes the antivirus/office case after `git pull` + relaunching `start.sh`.
If it still fails, run the network check and look at the "certificate received … by [...]" line:
```bash
.venv/bin/python -m pipeline.netcheck        # Windows: .venv\Scripts\python -m pipeline.netcheck
```
Issuer = your antivirus/company → turn off its "HTTPS / SSL scanning" (or whitelist the site).
Issuer = something unrelated to the site → the ISP/DNS is redirecting it; switch DNS to 1.1.1.1 or 8.8.8.8.

## Where data lives
```
seed/   tracked in git — a starter snapshot so the app has data on the very first launch
data/   NOT tracked — your live data. Created from seed/ automatically on first run;
        every refresh button and every watchlist Save writes here.
logs/   NOT tracked — one log file per job type
```
Because `data/` is gitignored, `git pull` for code updates never conflicts with your refreshed
data or watchlists. To start over from the starter data: delete `data/` and relaunch.
Back up = copy the `data/` folder.

## Keeping data fresh (Dashboard → 🔄 Data refresh)
There is **no cron**. Press **🔄 Refresh data** once per trading day after close (~2–5 min plus
~1 s per event re-scrape). It runs these steps in order, each a card with its own progress bar,
log, ▶ Run and ↻ Retry button:

| Card | What | Source | How it runs |
|---|---|---|---|
| Symbol list | new listings / delistings | Angel One ∩ Upstox | ⏱ auto, inside Refresh data |
| Prices (OHLCV) | full adjusted history, ~90 s (threaded, 500/batch) | Yahoo `yf.download` | 🔘 manual (Refresh data) |
| Corporate events | which symbols need a re-scrape: new / split / bonus / demerger / results / 120-day stale | NSE corporate-actions + board-meetings ∪ Yahoo split column | ⏱ auto |
| screener.in scrape | sector, shares (→ market cap), EPS (→ P/E) | screener.in | ⏱ auto for event-due symbols; 🔘 full re-scrape ~45–60 min |
| Earnings history | 13 quarters + ~12 years + TTM: Sales, Net Profit, EPS | same screener page | ⏱ auto with every scrape |

Shares/EPS only change on events, so nothing is re-scraped on a timer and Yahoo `.info` is no
longer pulled (market cap = price × screener shares). Event detection backtested on 18 months:
168/172 NSE splits/bonuses/demergers caught (misses = preference-share bonuses, equity unchanged);
screener shows new results by the next day for ~83% of companies, so results are retried up to
7 days. screener.in rate-limits at ~1 request/s per IP, so the full re-scrape can't be parallelised.

One job at a time; keep the app (and the computer) awake until it finishes — closing the app
kills a running job, and nothing is half-written (just press it again). Same from a terminal:
```bash
.venv/bin/python run_daily.py --mode daily     # or recover | universe | recover-events | scrape | recover-sector | recover-financials | retag
.venv/bin/python run_daily.py --mode daily --limit 200   # quick smoke test
```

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
  **💾 Save** to write them to `data/watchlists.csv` (shared by every browser tab on this computer).
  **↻ Reload** discards unsaved edits and re-reads the file.
  - **Active list:** pick it in the sidebar (**Active watchlist**); it's also shown with a 🎯 marker on
    the page. Every in-row ☆ button and the detail-page star add to *that* list.
  - **Two tabs editing at once are safe (symbol-level merge):** Save doesn't overwrite the file with your
    copy. It records your individual edits (add/remove-stock, create/delete-list) and, on Save, re-reads
    the file on disk and **replays just those edits** onto it. So two people editing at once — even the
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

## Known limitations (honest)
- **Market-cap coverage is ~100%** now that screener.in backfills the microcaps Yahoo `.info` can't
  supply (see refresh section). Residual gaps are only brand-new tickers screener hasn't indexed yet or
  genuine renames/demergers (ZOMATO→ETERNAL) — those still get price/momentum from history and self-heal
  once the ticker resolves + the next screener scrape runs. Screener caps are refreshed by the
  events check (or the full re-scrape button); they're point-in-time shares, so the daily cap stays
  fresh (price × shares) and a split/bonus/demerger triggers a re-scrape via the events check.
- Corporate-actions ledger (`corp_actions.parquet`) + events report are **not produced yet** —
  the dashboard's Events tab degrades cleanly (shows "none recorded"). Splits/bonuses are
  silently price-adjusted (`auto_adjust=True`) but not surfaced as events. Follow-up work.
- NSE event feeds are unofficial endpoints; if NSE is unreachable the events check falls back to
  Yahoo splits + new + stale and says so on the card (press ↻ Retry later).

## Data sources (in brief)
- **Prices/OHLCV** — Yahoo Finance (`yfinance`). `listing_date` = first day Yahoo has prices (sticky).
- **Sector/industry, P/E, market-cap fallback** — screener.in only. P/E = today's price ÷ EPS stored at
  scrape time (re-scrape after results); blank `—` = screener shows P/E 0.00 (loss-maker) or not scraped.
  Market cap = price × shares (Yahoo `.info` first, screener implied shares for the microcaps Yahoo lacks).
- **Universe** — Angel One scrip master ∩ Upstox ISIN list (public, no login), refreshed on each daily run.
