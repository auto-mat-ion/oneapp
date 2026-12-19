@echo off
setlocal
set "GIT_ASK_YESNO=false"
cd /d "%~dp0"

REM 4. Launch
echo Starting replybot...
echo 1 | ..\.venv\Scripts\python.exe replybot.py

REM  pause
