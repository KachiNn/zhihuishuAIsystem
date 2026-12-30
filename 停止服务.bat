@echo off
cd /d "%~dp0"
set "PYTHONHOME="
set "PYTHONPATH="
set "PY=%~dp0runtime\python.exe"
if not exist "%PY%" set "PY=%~dp0.venv\Scripts\python.exe"
if not exist "%PY%" (
    echo [ERROR] Python runtime not found.
    pause
    exit /b 1
)
"%PY%" -s "%~dp0stop_server.py"
if errorlevel 1 pause
