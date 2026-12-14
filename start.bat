@echo off
rem TetherFlow launcher: backend + dashboard in one double-click.
rem No PowerShell execution-policy dance; this is plain cmd.
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo No .venv found. One-time setup:
  echo   python -m venv .venv
  echo   .venv\Scripts\pip install -r requirements.txt
  pause
  exit /b 1
)
echo Starting TetherFlow dashboard at http://127.0.0.1:8000/
echo Keep this window open. Ctrl+C stops the backend (not the model stack).
start "" http://127.0.0.1:8000/
".venv\Scripts\python.exe" -m uvicorn backend.app:app --host 127.0.0.1 --port 8000 --no-access-log
pause
