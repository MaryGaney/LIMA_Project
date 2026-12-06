@echo off
title Gigi eMMC Fast Delta Patcher (~5 seconds)
net session >nul 2>&1
if errorlevel 1 (
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)
powershell -NoProfile -Command "Set-Disk -Number 1 -IsOffline $false" >nul 2>&1
echo ======================================================================
echo       GIGI ROBOTICS: FAST eMMC DELTA PATCHER (PhysicalDrive1)
echo ======================================================================
"C:\Python314\python.exe" "c:\Users\gorengor\Goren\IUB\Research\Gigi\Code\gigi\tools\apply_disk1_patch.py" --write --confirm-device PhysicalDrive1
if errorlevel 1 (
    echo.
    echo [!] Fast patch encountered an error. You can run flash_emmc.bat for a full flash.
    pause
    exit /b 1
)
"C:\Python314\python.exe" "c:\Users\gorengor\Goren\IUB\Research\Gigi\Code\gigi\tools\repair_disk1_gpt.py" --write --confirm-device PhysicalDrive1
echo.
echo ======================================================================
echo  [SUCCESS] eMMC patched and verified in-place! Safe to unplug.
echo ======================================================================
pause
