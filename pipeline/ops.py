"""Per-operation status for the Data-refresh page.

One job (one run_daily.py process) can run several operations — the daily pull does universe →
prices → events. `begin(op)` prints an `@@op <op>` marker so the dashboard can split the job log
into one segment per operation (own progress bar + log box per card); `end(op, ...)` persists the
outcome to data/ops_state.json so each card shows its last result after the job has finished.
"""
import json
from datetime import datetime, timezone

import config

OPS = ("prices", "universe", "events", "scrape", "earnings")
MARK = "@@op"


def begin(op):
    print(f"{MARK} {op}", flush=True)


def load():
    try:
        return json.loads(config.OPS_STATE.read_text())
    except Exception:
        return {}


def end(op, status, summary, **extra):
    """status: 'ok' | 'partial' | 'failed' | 'skipped'."""
    st = load()
    st[op] = {"status": status, "summary": summary,
              "ended_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"), **extra}
    config.OPS_STATE.write_text(json.dumps(st, indent=2, default=str))
    icon = {"ok": "✅", "partial": "⚠️", "failed": "❌", "skipped": "⏭️"}.get(status, "")
    print(f"[{op}] {icon} {summary}", flush=True)
