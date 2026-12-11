@echo off
set "PATH=%SystemRoot%\System32;%SystemRoot%;%SystemRoot%\System32\Wbem;%SystemRoot%\System32\WindowsPowerShell\v1.0;%PATH%"
title Install Drone AI
cd /d "%~dp0"
set "DEST=%USERPROFILE%\DroneAI"
echo Installing Drone AI into %DEST% ...
if not exist "%DEST%" mkdir "%DEST%"

copy /Y "%~dp0*.py"  "%DEST%\" >nul
copy /Y "%~dp0*.ps1" "%DEST%\" >nul
copy /Y "%~dp0DroneAI.bat" "%DEST%\" >nul
if exist "%USERPROFILE%\yolo11n.pt" copy /Y "%USERPROFILE%\yolo11n.pt" "%DEST%\" >nul

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
 "$d=[Environment]::GetFolderPath('Desktop');" ^
 "$s=(New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $d 'Drone AI.lnk'));" ^
 "$s.TargetPath='%DEST%\DroneAI.bat';" ^
 "$s.WorkingDirectory='%DEST%';" ^
 "$s.IconLocation='%SystemRoot%\System32\imageres.dll,76';" ^
 "$s.Description='Drone object detection + phone controller';" ^
 "$s.Save(); Write-Host ('Shortcut created: ' + (Join-Path $d 'Drone AI.lnk'))"

echo.
echo Done. Double-click "Drone AI" on your Desktop to start.
pause
