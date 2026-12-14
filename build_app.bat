@echo off
rem build_app.bat - builds the Drone AI app for teachers: dist\DroneAI-Windows.zip
rem The zip holds DroneAI.exe with Python, the AI packages and all four models, so a
rem teacher's laptop needs no Python. Needs Python 3.11 and internet; the first build
rem downloads about 1 GB into build\ (kept for the next build, never committed).
set "PATH=%SystemRoot%\System32;%SystemRoot%;%SystemRoot%\System32\WindowsPowerShell\v1.0;%PATH%"
setlocal
cd /d "%~dp0"
set "VENV=build\venv"
set "PY=%VENV%\Scripts\python.exe"

if not exist "%PY%" (
    echo [1/5] Creating a clean build environment...
    python -m venv "%VENV%" || goto fail
)
echo [2/5] Installing the exact package versions...
"%PY%" -m pip install -q --disable-pip-version-check -r requirements-app.txt || goto fail

echo [3/5] Checking the models...
if not exist yolo11n.pt "%PY%" -c "from ultralytics import YOLO; YOLO('yolo11n.pt')" || goto fail
if not exist yolo11n-pose.pt "%PY%" -c "from ultralytics import YOLO; YOLO('yolo11n-pose.pt')" || goto fail
if not exist face_recognition_sface_2021dec.onnx "%PY%" faces.py --download || goto fail
for %%m in (yolo11n.pt yolo11n-pose.pt face_detection_yunet_2023mar.onnx face_recognition_sface_2021dec.onnx) do (
    if not exist %%m ( echo Missing model %%m & goto fail )
)

echo [4/5] Packing the app (a few minutes)...
"%PY%" -m PyInstaller app_main.py --name DroneAI --onedir --console --noconfirm --clean ^
    --distpath build\dist --workpath build\work --specpath build ^
    --add-data "%CD%\yolo11n.pt;." ^
    --add-data "%CD%\yolo11n-pose.pt;." ^
    --add-data "%CD%\face_detection_yunet_2023mar.onnx;." ^
    --add-data "%CD%\face_recognition_sface_2021dec.onnx;." ^
    --collect-all ultralytics ^
    --collect-all torchvision ^
    --hidden-import lap --copy-metadata lap ^
    --log-level WARN || goto fail
copy /y "App README.txt" "build\dist\DroneAI\README.txt" >nul || goto fail
echo       Checking that every model runs inside the app...
"build\dist\DroneAI\DroneAI.exe" --self-test || goto fail

echo [5/5] Zipping...
if not exist dist mkdir dist
if exist dist\DroneAI-Windows.zip del dist\DroneAI-Windows.zip
tar -a -c -f dist\DroneAI-Windows.zip -C build\dist DroneAI || goto fail
echo.
echo Done: %CD%\dist\DroneAI-Windows.zip
exit /b 0

:fail
echo.
echo Build failed - see the messages above.
exit /b 1
