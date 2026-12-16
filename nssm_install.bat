@echo off
REM ============================================================
REM NSSM service installer for consumables-reminder
REM Usage (run as Administrator):
REM   1. Download nssm.exe and put it next to this script (or in PATH)
REM   2. Edit SERVICE_NAME / APP_DIR below if needed
REM   3. Run: nssm_install.bat
REM ============================================================

setlocal

set SERVICE_NAME=consumables-reminder
set APP_DIR=%~dp0
set PYTHON=%APP_DIR%.venv\Scripts\python.exe
set NSSM=nssm.exe

if not exist "%PYTHON%" (
    echo [ERROR] Python venv not found: %PYTHON%
    echo Please create venv first: python -m venv .venv ^&^& .venv\Scripts\pip install -r requirements.txt
    exit /b 1
)

if not exist "%APP_DIR%.env" (
    echo [ERROR] .env not found. Copy .env.example to .env and set APP_SECRET_KEY / CONFIG_ENCRYPT_KEY.
    exit /b 1
)

echo [1/3] Upgrading database schema to head (alembic)...
pushd "%APP_DIR%"
"%PYTHON%" -m alembic upgrade head
if errorlevel 1 (
    echo [ERROR] alembic upgrade failed. Backup data\app.db first, then check the error above.
    popd
    exit /b 1
)
popd
echo [2/3] Removing existing service (if any)...

echo [2/3] Removing existing service (if any)...
%NSSM% stop %SERVICE_NAME% >nul 2>&1
%NSSM% remove %SERVICE_NAME% confirm >nul 2>&1

echo [3/3] Installing service "%SERVICE_NAME%"...
%NSSM% install %SERVICE_NAME% "%PYTHON%" "%APP_DIR%app\main.py"
%NSSM% set %SERVICE_NAME% AppDirectory "%APP_DIR%"
%NSSM% set %SERVICE_NAME% AppStdout "%APP_DIR%logs\nssm_out.log"
%NSSM% set %SERVICE_NAME% AppStderr "%APP_DIR%logs\nssm_err.log"
%NSSM% set %SERVICE_NAME% AppRotateFiles 1
%NSSM% set %SERVICE_NAME% AppRotateBytes 10485760
%NSSM% set %SERVICE_NAME% Start SERVICE_AUTO_START
%NSSM% set %SERVICE_NAME% AppExit Default Restart
%NSSM% set %SERVICE_NAME% AppRestartDelay 5000

echo.
echo [OK] Service "%SERVICE_NAME%" installed with auto-start and crash-restart.
echo      Logs: %APP_DIR%logs\nssm_out.log / nssm_err.log
echo      Web UI will be available at http://localhost:8000 after service starts.
echo      Remove: nssm.exe remove %SERVICE_NAME% confirm

endlocal
