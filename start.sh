#!/usr/bin/env bash
# One command to set up (first time) and launch the NSE screener on macOS / Linux.
#   ./start.sh            -> creates .venv + installs deps on first run, then opens the dashboard
# Needs only Python 3.11+ on this computer. Everything (data, jobs, watchlists) stays local.
set -euo pipefail
cd "$(dirname "$0")"

PY=""
for c in python3.13 python3.12 python3.11 python3 python; do
  if command -v "$c" >/dev/null 2>&1 &&
     "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
    PY="$c"; break
  fi
done
if [ -z "$PY" ]; then
  echo "Python 3.11 or newer is required. Install it from https://www.python.org/downloads/ and re-run ./start.sh"
  exit 1
fi

if [ ! -x .venv/bin/python ]; then
  echo "First run: creating .venv with $("$PY" --version) ..."
  "$PY" -m venv .venv
fi
# reinstall only when requirements.txt changed since the last install
if ! cmp -s requirements.txt .venv/.installed-requirements 2>/dev/null; then
  echo "Installing dependencies ..."
  .venv/bin/python -m pip install --upgrade pip -q
  .venv/bin/python -m pip install -r requirements.txt -q
  cp requirements.txt .venv/.installed-requirements
fi

# skip Streamlit's interactive first-run "Email:" prompt (it would block the launch)
mkdir -p "$HOME/.streamlit"
[ -f "$HOME/.streamlit/credentials.toml" ] || printf '[general]\nemail = ""\n' > "$HOME/.streamlit/credentials.toml"

PORT="${PORT:-8501}"
echo "Opening http://localhost:$PORT  (Ctrl+C to stop)"
exec .venv/bin/python -m streamlit run dashboard/app.py \
  --server.port "$PORT" --server.address localhost --browser.gatherUsageStats false
