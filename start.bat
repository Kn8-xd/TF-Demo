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
netstat -anop TCP | findstr "127.0.0.1:8000" | findstr "LISTENING" >nul
if not errorlevel 1 (
  echo Something already listens on 127.0.0.1:8000 - probably an old TetherFlow backend.
  echo Opening the dashboard against it. Close that window first if it is stale.
  start "" http://127.0.0.1:8000/
  pause
  exit /b 0
)
echo Starting TetherFlow dashboard at http://127.0.0.1:8000/
echo Keep this window open. Ctrl+C stops the backend (not the model stack).
start /b cmd /c "for /l %%i in (1,1,40) do ((curl -s http://127.0.0.1:8000/api/health >nul 2>&1 && start "" http://127.0.0.1:8000/ && exit) & ping -n 2 127.0.0.1 >nul)"
".venv\Scripts\python.exe" -m uvicorn backend.app:app --host 127.0.0.1 --port 8000 --no-access-log
pause
