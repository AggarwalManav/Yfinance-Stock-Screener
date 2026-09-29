# Deploy — NSE Momentum Screener (v2, Yahoo-sourced)

Fully cloud-deployable. No Mac, no India IP. Free infra only.

```
GitHub Actions (US runner)         GitHub repo            Streamlit Community Cloud
─ daily 18:00 IST cron       ──▶   data/*.parquet   ──▶   always-on PUBLIC URL  ◀── anyone
─ python run_daily.py              (~250 KB, auto-      (view-only; refresh buttons
─ commit + push snapshot            redeploys on push)   auto-hidden on cloud)
```

Why this works where v1 couldn't: **v1 scraped NSE/Screener, which geoblock non-India IPs**
→ pull only ran on Manav's Mac. **v2 pulls from Yahoo Finance (yfinance), reachable from any
cloud IP** → the producer runs on GitHub's free runners. The Mac is out of the loop.

## One-time setup

### 1. Push this repo to GitHub
```bash
cd ~/nse-screener-v2
git init && git add -A && git commit -m "init: yfinance NSE screener"
gh repo create nse-screener-v2 --private --source . --push   # or create on github.com + push
```
The included data snapshot is committed so the dashboard has data on first deploy.

### 2. Producer runs itself
`.github/workflows/daily.yml` is already wired:
- Cron `30 12 * * 1-5` (18:00 IST, Mon–Fri) + a manual **Run workflow** button.
- Uses the built-in `GITHUB_TOKEN` (no secrets to set) with `contents: write` to commit the
  fresh snapshot back. Nothing to configure — it's live the moment the repo exists.
- First run: Actions tab → **daily-producer** → **Run workflow** to populate immediately.

### 3. Deploy the dashboard (Streamlit Community Cloud)
- share.streamlit.io → sign in with GitHub → **New app**.
- Repo `nse-screener-v2`, branch `main`, main file `dashboard/app.py`, Python **3.12**.
- **Deploy**. It installs `requirements.txt` and serves a public URL — share it with anyone.
- Auto-redeploys on every producer push, so viewers always see the latest snapshot.

## How refresh works
- **Automatic:** the GitHub Actions cron (18:00 IST, Mon–Fri) pulls fresh data, commits it,
  and Streamlit auto-redeploys. No machine of yours is involved.
- **Manual, from GitHub (zero setup):** Actions tab → **daily-producer** → **Run workflow**.
- **Manual, from inside the dashboard (optional):** a **🔄 Refresh data now** button that
  fires the same Actions workflow via the GitHub API — runs entirely on GitHub, no local
  machine. It only appears when a token is configured (below); otherwise the app is a clean
  read-only viewer.
- The dashboard always shows a green/amber **freshness banner** so viewers know the vintage.

### Enable the in-dashboard refresh button
1. **Create a fine-grained PAT** — github.com → Settings → Developer settings → Fine-grained
   tokens → *Generate new token*. Repo access: **only** `Yfinance-Stock-Screener`.
   Permissions: **Actions → Read and write** (nothing else). Copy the token.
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
  gitignored). Scope is Actions-only, so even if leaked it can't push code or read other repos.

## Local dev
```bash
python run_daily.py --limit 200      # quick smoke test (first 200 symbols)
python run_daily.py                  # full 2564-symbol universe
python run_daily.py --refresh-fund   # force a fundamentals re-pull (ignore 7-day TTL)
streamlit run dashboard/app.py       # view locally
```

## Known limitations (honest)
- ~10% of symbols miss fundamentals on Yahoo (renames/demergers: ZOMATO→ETERNAL, TATAMOTORS).
  They still get price/momentum from history; market-cap-dependent stages may drop them.
- Corporate-actions ledger (`corp_actions.parquet`) + events report are **not produced yet** —
  the dashboard's Events tab degrades cleanly (shows "none recorded"). Splits/bonuses are
  silently price-adjusted (`auto_adjust=True`) but not surfaced as events. Follow-up work.
- Symbol universe (`data/universe.csv`) is a static seed; renames/new listings need a periodic
  refresh of that file.
