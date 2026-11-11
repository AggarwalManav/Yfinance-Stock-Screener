"""In-app job runner — replaces GitHub Actions entirely (no GitHub CPU).

A dashboard button calls `start(mode, repo, token)`. That launches `run_daily.py --mode <mode>`
as a subprocess on the Streamlit host, in a background thread, with ONE job allowed at a time
(process-wide lock, shared by every viewer of the app). When the job finishes successfully, the
changed data files are committed to `main` in a single commit via the GitHub Git Data API
(blobs -> tree -> commit -> ref). This is the same kind of REST write the watchlist Save already
does: it is not an Actions run, so it uses no Actions minutes. The push makes Streamlit redeploy
with the new data.

State lives at module level, so it survives Streamlit reruns. A restart of the app container
(redeploy or sleep) kills a running job. Nothing is committed in that case, so re-click.
"""
import base64
import hashlib
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_FILES = ["data/daily_snapshot.parquet", "data/fundamentals_cache.parquet",
              "data/run_report.json", "data/universe.csv", "data/screener_sectors.csv"]
MODES = ("daily", "recover", "fundamentals", "recover-fund", "scrape", "recover-sector")
_API = "https://api.github.com"
_LOG_DIR = Path(os.environ.get("TMPDIR", "/tmp"))

_lock = threading.Lock()
_state = {"status": "idle", "mode": None, "started": None, "ended": None, "rc": None,
          "log": None, "pid": None, "rss_mb": None, "peak_rss_mb": None,
          "commit": None, "message": ""}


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


def tail(n=15):
    """Human-readable log tail (progress marker lines hidden)."""
    return "\n".join([l for l in _log_lines() if not l.startswith("@@progress")][-n:])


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


def start(mode, repo, token):
    """Start a job unless one is already running. Returns (ok, message). Never raises."""
    if mode not in MODES:
        return False, f"unknown mode {mode!r}"
    with _lock:
        if _state["status"] == "running":
            return False, f"'{_state['mode']}' is already running — wait for it to finish."
        log = _LOG_DIR / f"nse_job_{mode}_{int(time.time())}.log"
        _state.update(status="running", mode=mode, started=time.time(), ended=None, rc=None,
                      log=str(log), pid=None, rss_mb=None, peak_rss_mb=None, commit=None,
                      message="")
    threading.Thread(target=_run, args=(mode, repo, token, log), daemon=True).start()
    return True, f"'{mode}' started on the app server."


def _run(mode, repo, token, log):
    peak = 0.0
    try:
        with open(log, "w") as f:
            cmd = [sys.executable, "-u", "run_daily.py", "--mode", mode]
            if os.environ.get("NSE_JOB_LIMIT"):            # local smoke tests only
                cmd += ["--limit", os.environ["NSE_JOB_LIMIT"]]
            p = subprocess.Popen(cmd,
                                 cwd=ROOT, stdout=f, stderr=subprocess.STDOUT)
            _set(pid=p.pid)
            while p.poll() is None:
                r = _rss_mb(p.pid)
                if r:
                    peak = max(peak, r)
                    _set(rss_mb=r, peak_rss_mb=peak)
                time.sleep(2)
        rc = p.returncode
        if rc != 0:
            _set(status="failed", rc=rc, ended=time.time(), peak_rss_mb=round(peak, 1),
                 message=f"run_daily.py exited {rc} — nothing committed. See the log tail.")
            return
        if not token:
            _set(status="done", rc=0, ended=time.time(), peak_rss_mb=round(peak, 1),
                 message="Finished, but no gh_token is set — data updated on this server "
                         "only (lost on the next restart).")
            return
        sha, msg = commit_files(repo, token, DATA_FILES,
                                f"data: {mode} refresh {time.strftime('%Y-%m-%d', time.gmtime())}")
        _set(status="done" if sha or msg == "no change" else "failed", rc=0, ended=time.time(),
             peak_rss_mb=round(peak, 1), commit=sha, message=msg)
    except Exception as e:
        _set(status="failed", ended=time.time(), peak_rss_mb=round(peak, 1) or None,
             message=f"{type(e).__name__}: {str(e)[:200]}")


def _git_blob_sha(data: bytes):
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def commit_files(repo, token, paths, message, branch="main", root=ROOT, retries=3):
    """Commit the local versions of `paths` to `branch` as ONE commit, skipping files that
    are unchanged. Returns (commit_sha | None, message)."""
    import requests
    h = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
         "X-GitHub-Api-Version": "2022-11-28"}
    base = f"{_API}/repos/{repo}"

    def ok(r, *codes):
        if r.status_code not in codes:
            raise RuntimeError(f"GitHub {r.request.method} {r.url.split(repo)[-1]} -> "
                               f"{r.status_code}: {r.text[:150]}")
        return r.json()

    for attempt in range(retries):
        head = ok(requests.get(f"{base}/git/ref/heads/{branch}", headers=h, timeout=20), 200)["object"]["sha"]
        tree = ok(requests.get(f"{base}/git/commits/{head}", headers=h, timeout=20), 200)["tree"]["sha"]
        remote = {}
        for d in sorted({str(Path(p).parent) for p in paths}):
            r = requests.get(f"{base}/contents/{d}", headers=h, params={"ref": head}, timeout=20)
            if r.status_code == 200:
                remote.update({e["path"]: e["sha"] for e in r.json() if e.get("type") == "file"})
        entries = []
        for p in paths:
            fp = Path(root) / p
            if not fp.exists():
                continue
            data = fp.read_bytes()
            if remote.get(p) == _git_blob_sha(data):
                continue
            blob = ok(requests.post(f"{base}/git/blobs", headers=h, timeout=60,
                                    json={"content": base64.b64encode(data).decode(),
                                          "encoding": "base64"}), 201)["sha"]
            entries.append({"path": p, "mode": "100644", "type": "blob", "sha": blob})
        if not entries:
            return None, "no change"
        new_tree = ok(requests.post(f"{base}/git/trees", headers=h, timeout=30,
                                    json={"base_tree": tree, "tree": entries}), 201)["sha"]
        c = ok(requests.post(f"{base}/git/commits", headers=h, timeout=30,
                             json={"message": message, "tree": new_tree, "parents": [head]}), 201)["sha"]
        r = requests.patch(f"{base}/git/refs/heads/{branch}", headers=h, timeout=30,
                           json={"sha": c, "force": False})
        if r.status_code == 200:
            names = ", ".join(Path(e["path"]).name for e in entries)
            return c, f"Committed {len(entries)} file(s) ({names}) as {c[:7]}."
        if r.status_code == 422 and attempt < retries - 1:   # main moved (e.g. watchlist save) — rebase onto it
            time.sleep(1)
            continue
        ok(r, 200)
    return None, "ref update kept conflicting"
