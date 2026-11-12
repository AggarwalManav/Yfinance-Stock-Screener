"""In-app job runner. Everything runs on THIS computer — no cloud, no GitHub.

A dashboard button calls `start(mode)`. That launches `run_daily.py --mode <mode>` as a
subprocess in a background thread, with ONE job allowed at a time (process-wide lock, shared by
every browser tab). The job writes straight into data/; the dashboard reloads it when it ends.

State lives at module level, so it survives Streamlit reruns. Stopping the app kills a running
job; data files are only replaced at the end of each stage, so just press the button again.
"""
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODES = ("daily", "recover", "universe", "recover-events", "scrape", "recover-sector",
         "recover-financials", "retag")
OP_MARK = "@@op "
_LOG_DIR = ROOT / "logs"
_LOG_DIR.mkdir(exist_ok=True)

_lock = threading.Lock()
_state = {"status": "idle", "mode": None, "started": None, "ended": None, "rc": None,
          "log": None, "pid": None, "rss_mb": None, "peak_rss_mb": None, "message": ""}


def state():
    with _lock:
        return dict(_state)


def _set(**kw):
    with _lock:
        _state.update(kw)


def _rss_mb(pid):
    """Live RSS of the child (Linux /proc; None elsewhere)."""
    try:
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return round(int(line.split()[1]) / 1024, 1)
    except Exception:
        return None
    return None


def _log_lines():
    p = state()["log"]
    try:
        return Path(p).read_text(errors="replace").splitlines() if p else []
    except Exception:
        return []


def _hidden(l):
    return l.startswith("@@progress") or l.startswith(OP_MARK)


def tail(n=15):
    """Human-readable log tail (progress / op marker lines hidden)."""
    return "\n".join([l for l in _log_lines() if not _hidden(l)][-n:])


def _split_ops(lines):
    """{op: [lines]} by `@@op <op>` markers (pipeline/ops.py). Lines before the first marker go
    to '_pre'. An op seen twice in one job keeps both segments concatenated."""
    segs, cur = {}, "_pre"
    for l in lines:
        if l.startswith(OP_MARK):
            cur = l[len(OP_MARK):].strip()
            segs.setdefault(cur, [])
            continue
        segs.setdefault(cur, []).append(l)
    return segs


def _seg_progress(lines):
    for line in reversed(lines):
        if line.startswith("@@progress "):
            parts = line.split(" ", 3)
            try:
                return parts[3] if len(parts) > 3 else "", int(parts[1]), int(parts[2])
            except ValueError:
                return None
    return None


def op_view(op, n=12):
    """(source, progress, tail) for one operation card.
    source = 'live' (running job's current segment), 'job' (this or last job touched it),
    'saved' (logs/last_<op>.log from an earlier job) or None."""
    segs = _split_ops(_log_lines())
    if op in segs:
        lines = segs[op]
        live = state()["status"] == "running" and list(segs)[-1] == op
        src = "live" if live else "job"
    else:
        f = _LOG_DIR / f"last_{op}.log"
        if not f.exists():
            return None, None, ""
        lines, src = f.read_text(errors="replace").splitlines(), "saved"
    return src, _seg_progress(lines), "\n".join([l for l in lines if not _hidden(l)][-n:])


def current_op():
    segs = [k for k in _split_ops(_log_lines()) if k != "_pre"]
    return segs[-1] if segs and state()["status"] == "running" else None


def _save_segments(log):
    try:
        segs = _split_ops(Path(log).read_text(errors="replace").splitlines())
        for op, lines in segs.items():
            if op != "_pre":
                (_LOG_DIR / f"last_{op}.log").write_text("\n".join(lines) + "\n")
    except Exception:
        pass


def progress():
    """Latest (stage, done, total) the job reported via pipeline.progress, or None."""
    for line in reversed(_log_lines()):
        if line.startswith("@@progress "):
            parts = line.split(" ", 3)
            try:
                return parts[3] if len(parts) > 3 else "", int(parts[1]), int(parts[2])
            except ValueError:
                return None
    return None


def start(mode):
    """Start a job unless one is already running. Returns (ok, message). Never raises."""
    if mode not in MODES:
        return False, f"unknown mode {mode!r}"
    with _lock:
        if _state["status"] == "running":
            return False, f"'{_state['mode']}' is already running — wait for it to finish."
        log = _LOG_DIR / f"job_{mode}_{int(time.time())}.log"
        _state.update(status="running", mode=mode, started=time.time(), ended=None, rc=None,
                      log=str(log), pid=None, rss_mb=None, peak_rss_mb=None, message="")
    threading.Thread(target=_run, args=(mode, log), daemon=True).start()
    return True, f"'{mode}' started."


def _run(mode, log):
    peak = 0.0
    try:
        with open(log, "w") as f:
            cmd = [sys.executable, "-u", "run_daily.py", "--mode", mode]
            if os.environ.get("NSE_JOB_LIMIT"):            # local smoke tests only
                cmd += ["--limit", os.environ["NSE_JOB_LIMIT"]]
            p = subprocess.Popen(cmd, cwd=ROOT, stdout=f, stderr=subprocess.STDOUT)
            _set(pid=p.pid)
            while p.poll() is None:
                r = _rss_mb(p.pid)
                if r:
                    peak = max(peak, r)
                    _set(rss_mb=r, peak_rss_mb=peak)
                time.sleep(2)
        rc = p.returncode
        _save_segments(log)
        if rc != 0:
            _set(status="failed", rc=rc, ended=time.time(), peak_rss_mb=round(peak, 1) or None,
                 message=f"run_daily.py exited {rc}. See the log tail.")
        else:
            _set(status="done", rc=0, ended=time.time(), peak_rss_mb=round(peak, 1) or None,
                 message="Data saved to this computer.")
    except Exception as e:
        _set(status="failed", ended=time.time(), peak_rss_mb=round(peak, 1) or None,
             message=f"{type(e).__name__}: {str(e)[:200]}")
