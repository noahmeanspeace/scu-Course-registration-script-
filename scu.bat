@echo off
chcp 65001 >nul
setlocal
set "PY=%~dp0server\.venv\Scripts\python.exe"
if exist "%PY%" goto run
set "PY=python"
:run
"%PY%" "%~dp0server\scu_cli.py" %*
