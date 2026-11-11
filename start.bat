@echo off
rem One command to set up (first time) and launch the NSE screener on Windows.
rem Double-click this file, or run start.bat. Needs only Python 3.11+ (python.org installer,
rem tick "Add python.exe to PATH"). Everything (data, jobs, watchlists) stays on this computer.
setlocal
cd /d "%~dp0"

if exist ".venv\Scripts\python.exe" goto venv_ok
set "PY="
for %%C in ("py -3.13" "py -3.12" "py -3.11" "python") do (
  if not defined PY (
    %%~C -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>&1 && set "PY=%%~C"
  )
)
if not defined PY (
  echo Python 3.11 or newer is required. Install it from https://www.python.org/downloads/
  echo and tick "Add python.exe to PATH", then run start.bat again.
  pause
  exit /b 1
)
echo First run: creating .venv ...
%PY% -m venv .venv || (pause & exit /b 1)

:venv_ok
fc /b requirements.txt .venv\.installed-requirements >nul 2>&1
if errorlevel 1 (
  echo Installing dependencies ...
  ".venv\Scripts\python.exe" -m pip install --upgrade pip -q
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt -q || (pause & exit /b 1)
  copy /y requirements.txt .venv\.installed-requirements >nul
)

if "%PORT%"=="" set PORT=8501
echo Opening http://localhost:%PORT%  (close this window to stop)
".venv\Scripts\python.exe" -m streamlit run dashboard\app.py --server.port %PORT% --server.address localhost --browser.gatherUsageStats false
