"""Machine-readable progress lines for the dashboard's job status bar (dashboard/jobs.py).

`report(stage, done, total)` prints `@@progress <done> <total> <stage label>`. The job runner
reads the latest such line from the log to draw the bar; the human log tail hides them."""
PREFIX = "@@progress"


def report(stage, done, total):
    print(f"{PREFIX} {int(done)} {int(total)} {stage}", flush=True)
