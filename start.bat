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
set "TF_PORT=8000"
for /f "usebackq delims=" %%p in (`".venv\Scripts\python.exe" -c "import tomllib; print(tomllib.load(open('tetherflow.toml','rb')).get('ports',{}).get('backend',8000))" 2^>nul`) do set "TF_PORT=%%p"
netstat -anop TCP | findstr "127.0.0.1:%TF_PORT%" | findstr "LISTENING" >nul
if not errorlevel 1 (
  echo Something already listens on 127.0.0.1:%TF_PORT% - probably an old TetherFlow backend.
  echo Opening the dashboard against it. Close that window first if it is stale.
  start "" http://127.0.0.1:%TF_PORT%/
  pause
  exit /b 0
)
echo Starting TetherFlow dashboard at http://127.0.0.1:%TF_PORT%/
echo Keep this window open. Ctrl+C stops the backend (not the model stack).
start /b cmd /c "for /l %%i in (1,1,40) do ((curl -s http://127.0.0.1:%TF_PORT%/api/health >nul 2>&1 && start "" http://127.0.0.1:%TF_PORT%/ && exit) & ping -n 2 127.0.0.1 >nul)"
".venv\Scripts\python.exe" -m uvicorn backend.app:app --host 127.0.0.1 --port %TF_PORT% --no-access-log
pause
