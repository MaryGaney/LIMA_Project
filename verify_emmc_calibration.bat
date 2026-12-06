@echo off
title Gigi eMMC Calibration Verifier
net session >nul 2>&1
if errorlevel 1 (
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)
"C:\Python314\python.exe" "c:\Users\gorengor\Goren\IUB\Research\Gigi\Code\gigi\tools\verify_disk1_calibration.py"
echo.
pause
