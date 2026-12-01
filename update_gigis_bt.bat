@echo off
setlocal
title Gigi Classroom Bluetooth Fleet Auto-Updater
cd /d "%~dp0"

if exist "C:\Python314\python.exe" (
    set "PYTHON_EXE=C:\Python314\python.exe"
) else (
    set "PYTHON_EXE=python"
)

"%PYTHON_EXE%" "%~dp0tools\bt_fleet_updater.py" %*
echo.
pause
