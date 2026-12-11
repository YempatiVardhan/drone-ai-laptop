@echo off
rem Drone AI - one-click start (object detection + phone controller + follow)
set "PATH=%SystemRoot%\System32;%SystemRoot%;%SystemRoot%\System32\Wbem;%SystemRoot%\System32\WindowsPowerShell\v1.0;%PATH%"
set "DEST=%USERPROFILE%\DroneAI"
set "SRC=%USERPROFILE%\Downloads\DroneAI_setup"
if exist "%SRC%\DroneAI.bat" (
    if not exist "%DEST%" mkdir "%DEST%"
    copy /Y "%SRC%\*.*" "%DEST%\" >nul
)
if not exist "%DEST%\yolo11n.pt" if exist "%USERPROFILE%\yolo11n.pt" copy /Y "%USERPROFILE%\yolo11n.pt" "%DEST%\" >nul
if not exist "%DEST%\DroneAI.bat" (
    echo Drone AI files not found. Expected them in %SRC%
    pause
    exit /b 1
)
call "%DEST%\DroneAI.bat"
