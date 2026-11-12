"""Event detection: which symbols need a screener.in re-scrape TODAY.

Shares, EPS and the earnings tables only change on an EVENT, so instead of re-scraping the whole
universe on a timer we re-scrape just the symbols that had one. Triggers (backtested on 18 months
of real events, 2025-05..2026-11):

  new        not in screener_sectors.csv yet (new listing)
  split      split / bonus / consolidation — NSE corporate-actions feed  ∪  Yahoo "Stock Splits"
             (union caught 149/149 equity splits+bonuses; NSE alone 136/141, Yahoo alone 145/149)
  demerger   NSE feed "demerger" / "scheme of arrangement" → re-scrape the PARENT
             (Yahoo's split column caught 0/23 of these — NSE is the only source)
  results    NSE board meeting with financial results on date M → re-scrape from M+1
             (screener showed the new quarter by M+1 for 10/12, by M+2 for 33/34); retried daily
             until M+7 while screener's newest quarter is still the old one
  stale      last scrape older than STALE_DAYS (safety net for anything both feeds missed)

NSE endpoints are unofficial: every call is best-effort. If NSE is unreachable we still use the
Yahoo splits + new + stale triggers, and say so in the report — never fail the pull.
"""
import re
from datetime import date, datetime, timedelta

import pandas as pd

import config
from pipeline import progress

STALE_DAYS = 120
STALE_PER_DAY = 60   # oldest-first cap, so one big scrape cohort doesn't all come due on one day
RESULTS_RETRY_DAYS = 7
_NSE = "https://www.nseindia.com/api"
_HDR = {"User-Agent": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/130.0 Safari/537.36"),
        "Accept": "application/json,*/*", "Referer": "https://www.nseindia.com/"}
SPLIT_RE = re.compile(r"split|sub-division|bonus|consolidation", re.I)
DEMERGER_RE = re.compile(r"demerg|arrangement", re.I)
RESULTS_RE = re.compile(r"financial result", re.I)
_PREF_RE = re.compile(r"ncrps|preference", re.I)   # bonus PREFERENCE shares: equity unchanged


def _get(session, path):
    r = session.get(f"{_NSE}/{path}", timeout=30)
    r.raise_for_status()
    j = r.json()
    return j if isinstance(j, list) else j.get("data", [])


def fetch_nse(since: date, until: date):
    """(corporate_actions, board_meetings, error_or_None) for [since, until]."""
    import requests
    s = requests.Session()
    s.headers.update(_HDR)
    f, t = since.strftime("%d-%m-%Y"), until.strftime("%d-%m-%Y")
    try:
        ca = _get(s, f"corporates-corporateActions?index=equities&from_date={f}&to_date={t}")
        bm = _get(s, f"corporate-board-meetings?index=equities&from_date={f}&to_date={t}")
        return ca, bm, None
    except Exception as e:
        return [], [], f"{type(e).__name__}: {str(e)[:80]}"


def _d(s, fmt="%d-%b-%Y"):
    try:
        return datetime.strptime(str(s).strip(), fmt).date()
    except ValueError:
        return None


def expected_quarter(meeting: date) -> str:
    """Quarter a results meeting reports on = the last quarter-end (Mar/Jun/Sep/Dec) strictly
    before the meeting date, in screener's header format ('Sep 2026')."""
    y, m = meeting.year, meeting.month
    while True:
        m -= 1
        if m == 0:
            y, m = y - 1, 12
        if m in (3, 6, 9, 12):
            return date(y, m, 1).strftime("%b %Y")


def _qkey(q):
    d = _d(q, "%b %Y")
    return (d.year, d.month) if d else (0, 0)


def due_for_rescrape(symbols, scr_rows, yahoo_splits, today=None, ca=None, bm=None, nse_err=None):
    """Return ({symbol: [reasons]}, info). `scr_rows` = screener_sectors rows keyed by symbol
    (needs fetched_at, scr_latest_q); `yahoo_splits` = {symbol: [iso dates]} from the OHLCV pull.
    `ca`/`bm` = NSE feeds (fetched here if None). Pure given its inputs → backtestable."""
    today = today or pd.Timestamp.now(tz="Asia/Kolkata").date()
    if ca is None or bm is None:
        ca, bm, nse_err = fetch_nse(today - timedelta(days=STALE_DAYS), today)
    syms = set(symbols)
    due = {}

    def add(sym, why):
        if sym in syms:
            due.setdefault(sym, [])
            if why not in due[sym]:
                due[sym].append(why)

    def scraped_on(sym):
        r = scr_rows.get(sym) or {}
        ts = pd.to_datetime(r.get("fetched_at") or None, errors="coerce", utc=True)
        return None if pd.isna(ts) else ts.tz_convert("Asia/Kolkata").date()

    stale = []
    for s in syms:
        last = scraped_on(s)
        if s not in scr_rows:
            add(s, "new")
        elif last is None or (today - last).days > STALE_DAYS:
            stale.append(((today - last).days if last else 10**6, s))
    for _, s in sorted(stale, reverse=True)[:STALE_PER_DAY]:
        add(s, "stale")

    for x in ca:
        sym, ex, subj = x.get("symbol"), _d(x.get("exDate")), str(x.get("subject", ""))
        if not sym or not ex or ex > today:
            continue
        last = scraped_on(sym)
        if last is not None and last >= ex:
            continue                                   # already scraped on/after the ex-date
        if SPLIT_RE.search(subj) and not _PREF_RE.search(subj):
            add(sym, f"split/bonus {ex.isoformat()} (NSE)")
        elif DEMERGER_RE.search(subj) and not _PREF_RE.search(subj):
            add(sym, f"demerger {ex.isoformat()} (NSE)")

    for sym, dates in (yahoo_splits or {}).items():
        last = scraped_on(sym)
        for ds in dates:
            dd = _d(ds, "%Y-%m-%d")
            if dd and dd <= today and (last is None or last < dd):
                add(sym, f"split/bonus {dd.isoformat()} (Yahoo)")

    latest_meeting = {}
    for x in bm:
        if not RESULTS_RE.search(f"{x.get('bm_purpose', '')} {x.get('bm_desc', '')}"):
            continue
        sym, m = x.get("bm_symbol"), _d(x.get("bm_date"))
        if sym and m and m < today and (sym not in latest_meeting or m > latest_meeting[sym]):
            latest_meeting[sym] = m
    for sym, m in latest_meeting.items():
        last = scraped_on(sym)
        exp = expected_quarter(m)
        have = (scr_rows.get(sym) or {}).get("scr_latest_q", "")
        if last is None or last <= m:
            add(sym, f"results {m.isoformat()}")
        elif (have and _qkey(have) < _qkey(exp) and (today - m).days <= RESULTS_RETRY_DAYS
              and last < today):
            add(sym, f"results {m.isoformat()} (retry: screener still shows {have})")

    info = {"nse_ok": nse_err is None, "nse_error": nse_err, "n_actions": len(ca),
            "n_meetings": len(bm), "checked": len(syms)}
    return due, info


def stage(done, total):
    progress.report("Corporate events check", done, total)
