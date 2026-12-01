@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -m pbd_organizer web
) else (
    python -m pbd_organizer web
)
pause
