@echo off
cd /d "%~dp0"
set "PYTHONHOME="
set "PYTHONPATH="
set "NO_PROXY=127.0.0.1,localhost"
set "no_proxy=127.0.0.1,localhost"
set "PY=%~dp0runtime\python.exe"
if not exist "%PY%" set "PY=%~dp0.venv\Scripts\python.exe"
if not exist "%PY%" (
    echo [ERROR] Python runtime not found: runtime\python.exe or .venv\Scripts\python.exe
    pause
    exit /b 1
)
"%PY%" -s "%~dp0launch.py"
if errorlevel 1 pause
