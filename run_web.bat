@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -m docclean.web %*
) else (
    python -m docclean.web %*
)
if errorlevel 1 pause
endlocal
