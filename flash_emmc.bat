@echo off
title Gigi eMMC Direct Golden Image Flasher
net session >nul 2>&1
if errorlevel 1 (
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)
powershell -NoProfile -Command "Set-Disk -Number 1 -IsOffline $false" >nul 2>&1
"C:\Python314\python.exe" "C:\Users\gorengor\Goren\IUB\Research\Gigi\emmc\flash_emmc.py"
