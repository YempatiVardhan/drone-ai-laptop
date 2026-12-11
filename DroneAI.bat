@echo off
set "PATH=%SystemRoot%\System32;%SystemRoot%;%SystemRoot%\System32\Wbem;%SystemRoot%\System32\WindowsPowerShell\v1.0;%PATH%"
setlocal
title Drone AI
cd /d "%~dp0"
color 0B
echo ==============================================================
echo                       DRONE AI  -  DW-M3
echo ==============================================================
echo.
echo  Switch the drone ON and put it flat on the ground.
echo  Close the KY UFO app on your phone.
echo.
echo   [1] Phone controller + object detection (all objects) + follow  (default)
echo   [2] Object detection only  (fly with the physical remote)
echo   [3] Gyro calibration
echo   [4] Props-OFF motor test
echo.
choice /c 1234 /t 10 /d 1 /n /m "Choose 1-4 (auto-starts 1 in 10 s): "
set MODE=%errorlevel%
echo.

rem ---------------------------------------------------------------- 1. python packages
echo [1/5] Checking Python packages...
python -c "import ultralytics, lap, cv2; cv2.namedWindow('t'); cv2.destroyAllWindows()" >nul 2>&1
if errorlevel 1 (
    echo       Missing or broken packages - installing ^(needs internet^)...
    python -m pip install -q ultralytics lap
    python -m pip uninstall -y -q opencv-python-headless >nul 2>&1
    python -m pip install -q --force-reinstall --no-deps opencv-python
    python -c "import ultralytics, lap, cv2; cv2.namedWindow('t'); cv2.destroyAllWindows()" >nul 2>&1
    if errorlevel 1 (
        echo       Could not fix the packages. Connect to normal internet and run this again.
        pause & exit /b 1
    )
)
if not exist yolo11n-pose.pt (
    echo       Downloading the gesture ^(pose^) model ^(needs internet^)...
    python -c "from ultralytics import YOLO; YOLO('yolo11n-pose.pt')" >nul 2>&1
    if not exist yolo11n-pose.pt echo       Pose model not downloaded - gestures will be unavailable until you run this with internet.
)
if not exist yolo11n.pt (
    echo       Downloading the YOLO model ^(needs internet^)...
    python -c "from ultralytics import YOLO; YOLO('yolo11n.pt')"
    if not exist yolo11n.pt ( echo       Model download failed - connect to internet and retry. & pause & exit /b 1 )
)
echo       OK

rem ---------------------------------------------------------------- 2. drone WiFi
echo [2/5] Connecting to the drone WiFi...
set "PROF="
for /f "tokens=2 delims=:" %%a in ('netsh wlan show profiles ^| findstr /i "FLOW-UFO"') do if not defined PROF set "PROF=%%a"
if defined PROF set "PROF=%PROF:~1%"
netsh wlan show interfaces | findstr /i "FLOW-UFO" >nul
if not errorlevel 1 goto wifiok
if not defined PROF goto noprofile
netsh wlan connect name="%PROF%" >nul
set /a TRIES=0
:waitwifi
timeout /t 1 /nobreak >nul
netsh wlan show interfaces | findstr /i "FLOW-UFO" >nul
if not errorlevel 1 goto wifiok
set /a TRIES+=1
if %TRIES% lss 20 goto waitwifi
echo       Could not join FLOW-UFO. Is the drone switched on?
pause
exit /b 1
:noprofile
echo       No FLOW-UFO WiFi saved yet. Connect to it once by hand from the WiFi menu,
echo       then run this again.
pause
exit /b 1
:wifiok
echo       Connected to the drone
timeout /t 2 /nobreak >nul

if "%MODE%"=="3" goto calibrate
if "%MODE%"=="4" goto motortest
if "%MODE%"=="2" goto detectonly

rem ---------------------------------------------------------------- 3. hotspot for the phone
echo [3/5] Starting the hotspot for your phone...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0hotspot.ps1"
echo       On the phone: join that hotspot, turn mobile data OFF.

rem ---------------------------------------------------------------- 4. firewall (asks once)
echo [4/5] Checking firewall...
netsh advfirewall firewall show rule name="DroneWeb8000" >nul 2>&1
if errorlevel 1 netsh advfirewall firewall show rule name="Drone web 8000" >nul 2>&1
if errorlevel 1 (
    echo       Allowing the phone page through the firewall - click YES on the Windows prompt.
    powershell -NoProfile -Command "Start-Process netsh -ArgumentList 'advfirewall firewall add rule name=DroneWeb8000 dir=in action=allow protocol=TCP localport=8000' -Verb RunAs -Wait"
)
echo       OK

rem ---------------------------------------------------------------- 5. go
echo [5/5] Starting the controller...
echo.
echo   ************************************************************
echo     On your phone open:   192.168.137.1:8000
echo     Hold the phone sideways, tap "Full screen".
echo     Laptop window keys:  x = EMERGENCY STOP   q = quit
echo   ************************************************************
echo.
set OPENCV_FFMPEG_CAPTURE_OPTIONS=rtsp_transport;udp
python drone_web.py
goto end

:detectonly
echo [3/3] Starting object detection (no flight control)...
echo       Left-click an object to lock on, q to quit.
set OPENCV_FFMPEG_CAPTURE_OPTIONS=rtsp_transport;udp
python drone_track.py
goto end

:calibrate
echo Calibrating - keep the drone flat and still...
python -c "from drone_control import Drone; import time; d=Drone(); d.start(); d.enable_control(); d.calibrate(); time.sleep(4); d.stop()"
echo Done - the drone lights should be steady now.
goto end

:motortest
echo PROPELLERS MUST BE OFF.
python drone_test.py
goto end

:end
echo.
pause
