@echo off
net session >nul 2>&1
if errorlevel 1 (
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)
powershell -NoProfile -Command "Set-Disk -Number 1 -IsOffline $false"
"C:\Python314\python.exe" "C:\Users\gorengor\Goren\IUB\Research\Gigi\emmc\flash_emmc.py" "C:\Users\gorengor\Goren\IUB\Research\Gigi\emmc\gigi_golden_20261014.img" <nul
"C:\Python314\python.exe" "c:\Users\gorengor\Goren\IUB\Research\Gigi\Code\gigi\tools\repair_disk1_gpt.py" --write --confirm-device PhysicalDrive1 > "c:\Users\gorengor\Goren\IUB\Research\Gigi\Code\gigi\scratch\inspect_emmc_stdout.log" 2>&1
"C:\Python314\python.exe" "c:\Users\gorengor\Goren\IUB\Research\Gigi\Code\gigi\tools\inspect_disk1.py" >> "c:\Users\gorengor\Goren\IUB\Research\Gigi\Code\gigi\scratch\inspect_emmc_stdout.log" 2>&1
echo DONE
