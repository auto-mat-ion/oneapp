@echo off
setlocal

set "APP_DIR=%~dp0"
for %%I in ("%APP_DIR%..\..") do set "PROJECT_DIR=%%~fI"
set "PYTHON=%PROJECT_DIR%\.venv\Scripts\python.exe"
if not exist "%PYTHON%" set "PYTHON=python"

"%PYTHON%" -c "import fastapi, uvicorn, mysql.connector, dotenv" >nul 2>&1
if errorlevel 1 (
    echo Installing API dependencies...
    "%PYTHON%" -m pip install -r "%APP_DIR%requirements.txt"
    if errorlevel 1 goto setup_failed
)

if not exist "%APP_DIR%frontend\node_modules" (
    echo Installing frontend dependencies...
    pushd "%APP_DIR%frontend"
    call npm install --no-package-lock
    if errorlevel 1 (
        popd
        goto setup_failed
    )
    popd
)

start "Replybot API" /D "%APP_DIR%" cmd /k ""%PYTHON%" -m uvicorn main:app --host 127.0.0.1 --port 8000"
start "Replybot UI" /D "%APP_DIR%frontend" cmd /k "npm run dev -- --host 127.0.0.1"
timeout /t 3 /nobreak >nul
start "" "http://127.0.0.1:5173"
exit /b 0

:setup_failed
echo Dependency setup failed. Review the error above and try again.
pause
exit /b 1