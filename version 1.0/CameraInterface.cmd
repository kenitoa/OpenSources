@echo off
setlocal EnableExtensions

set "ROOT=%~dp0"
set "CAMERA_ROOT=%ROOT%Camera\"
set "AUDIO_ROOT=%ROOT%Audio\"
set "ANALYZER_ROOT=%ROOT%analyzer\"
set "TRANSFORM_ROOT=%ROOT%Transform\"
set "PYTHON_EXE="
set "PYTHON_ARGS="
set "APP_ARGS="

if exist "%LOCALAPPDATA%\Python\pythoncore-3.11-64\python.exe" set "PYTHON_EXE=%LOCALAPPDATA%\Python\pythoncore-3.11-64\python.exe"
if not defined PYTHON_EXE if exist "%LOCALAPPDATA%\Python\pythoncore-3.12-64\python.exe" set "PYTHON_EXE=%LOCALAPPDATA%\Python\pythoncore-3.12-64\python.exe"
if not defined PYTHON_EXE if exist "%LOCALAPPDATA%\Python\pythoncore-3.10-64\python.exe" set "PYTHON_EXE=%LOCALAPPDATA%\Python\pythoncore-3.10-64\python.exe"
if not defined PYTHON_EXE if exist "%LOCALAPPDATA%\Python\pythoncore-3.14-64\python.exe" set "PYTHON_EXE=%LOCALAPPDATA%\Python\pythoncore-3.14-64\python.exe"
if not defined PYTHON_EXE if exist "%LOCALAPPDATA%\Python\bin\python.exe" set "PYTHON_EXE=%LOCALAPPDATA%\Python\bin\python.exe"

if not defined PYTHON_EXE (
    for /f "delims=" %%P in ('where python 2^>nul') do (
        if not defined PYTHON_EXE set "PYTHON_EXE=%%P"
    )
)

if not defined PYTHON_EXE (
    for /f "delims=" %%P in ('where py 2^>nul') do (
        if not defined PYTHON_EXE set "PYTHON_EXE=%%P"
    )
    if defined PYTHON_EXE set "PYTHON_ARGS=-3"
)

if not defined PYTHON_EXE (
    echo Python executable was not found.
    echo Install Python 3.10 or newer, then run this file again.
    pause
    exit /b 1
)

if /I "%~1"=="python-info" (
    "%PYTHON_EXE%" %PYTHON_ARGS% -c "import sys; print('CAMERA_INTERFACE_PYTHON_INFO executable=' + sys.executable + ' version=' + sys.version.replace(chr(10), ' '))"
    exit /b %ERRORLEVEL%
)

if /I "%~1"=="install" (
    echo Installing camera dependencies.
    "%PYTHON_EXE%" %PYTHON_ARGS% -m pip install -r "%CAMERA_ROOT%camera input\requirements.txt"
    if errorlevel 1 (
        echo Camera dependency install failed.
        echo.
        pause
        exit /b 1
    )
    echo Installing audio dependencies, including sounddevice.
    "%PYTHON_EXE%" %PYTHON_ARGS% -m pip install -r "%AUDIO_ROOT%Mike inputer\requirements.txt"
    if errorlevel 1 (
        echo Audio dependency install failed.
        echo.
        pause
        exit /b 1
    )
    "%PYTHON_EXE%" %PYTHON_ARGS% -c "import sounddevice; print('sounddevice import ok', sounddevice.__version__)"
    if errorlevel 1 (
        echo sounddevice was installed but could not be imported.
        echo Check the Python installation and audio runtime on this PC.
        echo.
        pause
        exit /b 1
    )
    echo.
    echo Dependency install finished. Run CameraInterface.cmd again.
    pause
    exit /b %ERRORLEVEL%
)

if /I "%~1"=="install-audio" (
    echo Installing audio dependencies, including sounddevice.
    "%PYTHON_EXE%" %PYTHON_ARGS% -m pip install -r "%AUDIO_ROOT%Mike inputer\requirements.txt"
    if errorlevel 1 (
        echo Audio dependency install failed.
        echo.
        pause
        exit /b 1
    )
    "%PYTHON_EXE%" %PYTHON_ARGS% -c "import sounddevice; print('sounddevice import ok', sounddevice.__version__)"
    if errorlevel 1 (
        echo sounddevice was installed but could not be imported.
        echo Check the Python installation and audio runtime on this PC.
        echo.
        pause
        exit /b 1
    )
    echo.
    echo Audio dependency install finished. Run CameraInterface.cmd audio-doctor to verify the microphone device.
    pause
    exit /b 0
)

if /I "%~1"=="audio-doctor" (
    "%PYTHON_EXE%" %PYTHON_ARGS% "%AUDIO_ROOT%Mike inputer\verify_live_audio_device.py"
    if errorlevel 1 (
        echo Audio device verification failed.
        echo Check Windows microphone privacy permissions, selected input device, and sounddevice installation.
        echo.
        pause
        exit /b 1
    )
    echo.
    pause
    exit /b 0
)


if /I "%~1"=="live-test" (
    shift
    "%PYTHON_EXE%" %PYTHON_ARGS% "%CAMERA_ROOT%camera input\verify_live_camera_audio.py" %2 %3 %4 %5 %6 %7 %8 %9
    if errorlevel 1 (
        echo Live camera/audio test failed.
        echo Check camera availability, microphone privacy permissions, and selected input device.
        echo.
        pause
        exit /b 1
    )
    echo.
    pause
    exit /b 0
)
if /I "%~1"=="doctor" (
    "%PYTHON_EXE%" %PYTHON_ARGS% "%ANALYZER_ROOT%verify_workspace_contracts.py"
    if errorlevel 1 (
        echo Workspace contract verification failed.
        echo.
        pause
        exit /b 1
    )
    "%PYTHON_EXE%" %PYTHON_ARGS% "%ANALYZER_ROOT%verify_launcher_contracts.py"
    if errorlevel 1 (
        echo Launcher contract verification failed.
        echo.
        pause
        exit /b 1
    )
    "%PYTHON_EXE%" %PYTHON_ARGS% "%ANALYZER_ROOT%verify_storage_policy.py"
    if errorlevel 1 (
        echo Storage policy verification failed.
        echo.
        pause
        exit /b 1
    )
    "%PYTHON_EXE%" %PYTHON_ARGS% "%CAMERA_ROOT%camera input\verify_profile_automation.py"
    if errorlevel 1 (
        echo Camera verification failed.
        echo.
        pause
        exit /b 1
    )
    "%PYTHON_EXE%" %PYTHON_ARGS% "%CAMERA_ROOT%motion detector\verify_motion_core.py"
    if errorlevel 1 (
        echo Motion detector verification failed.
        echo.
        pause
        exit /b 1
    )
    "%PYTHON_EXE%" %PYTHON_ARGS% "%ANALYZER_ROOT%verify_motion_analysis.py"
    if errorlevel 1 (
        echo Root motion analyzer verification failed.
        echo.
        pause
        exit /b 1
    )
    "%PYTHON_EXE%" %PYTHON_ARGS% "%ANALYZER_ROOT%verify_audio_analysis.py"
    if errorlevel 1 (
        echo Root audio analyzer verification failed.
        echo.
        pause
        exit /b 1
    )
    "%PYTHON_EXE%" %PYTHON_ARGS% "%ANALYZER_ROOT%verify_camera_audio_analyzer.py"
    if errorlevel 1 (
        echo Camera/audio analyzer verification failed.
        echo.
        pause
        exit /b 1
    )
    "%PYTHON_EXE%" %PYTHON_ARGS% "%TRANSFORM_ROOT%verify_audio_voice_transform.py"
    if errorlevel 1 (
        echo Audio voice transform verification failed.
        echo.
        pause
        exit /b 1
    )
    "%PYTHON_EXE%" %PYTHON_ARGS% "%ANALYZER_ROOT%verify_realtime_pipeline.py"
    if errorlevel 1 (
        echo Camera/audio realtime pipeline verification failed.
        echo.
        pause
        exit /b 1
    )
    "%PYTHON_EXE%" %PYTHON_ARGS% "%ANALYZER_ROOT%verify_training_pipeline.py"
    if errorlevel 1 (
        echo Camera/audio training pipeline verification failed.
        echo.
        pause
        exit /b 1
    )
    "%PYTHON_EXE%" %PYTHON_ARGS% "%AUDIO_ROOT%Mike inputer\verify_mike_inputer.py"
    if errorlevel 1 (
        echo Mike inputer verification failed.
        echo.
        pause
        exit /b 1
    )
    "%PYTHON_EXE%" %PYTHON_ARGS% "%AUDIO_ROOT%audio detector\verify_audio_detector.py"
    if errorlevel 1 (
        echo Audio detector verification failed.
        echo.
        pause
        exit /b 1
    )
    echo.
    pause
    exit /b %ERRORLEVEL%
)

if /I "%~1"=="storage-report" (
    "%PYTHON_EXE%" %PYTHON_ARGS% "%ANALYZER_ROOT%storage_policy.py"
    if errorlevel 1 (
        echo Storage report failed.
        echo.
        pause
        exit /b 1
    )
    echo.
    pause
    exit /b %ERRORLEVEL%
)

if /I "%~1"=="transform-audio" (
    "%PYTHON_EXE%" %PYTHON_ARGS% "%TRANSFORM_ROOT%audio_voice_transform.py"
    if errorlevel 1 (
        echo Audio voice transform failed.
        echo.
        pause
        exit /b 1
    )
    echo.
    pause
    exit /b %ERRORLEVEL%
)
if /I "%~1"=="analyze" (
    "%PYTHON_EXE%" %PYTHON_ARGS% "%TRANSFORM_ROOT%audio_voice_transform.py"
    if errorlevel 1 (
        echo Audio voice transform failed.
        echo.
        pause
        exit /b 1
    )
    "%PYTHON_EXE%" %PYTHON_ARGS% "%ANALYZER_ROOT%analyze_camera_audio.py"
    if errorlevel 1 (
        echo Camera/audio analyzer failed.
        echo.
        pause
        exit /b 1
    )
    "%PYTHON_EXE%" %PYTHON_ARGS% "%ANALYZER_ROOT%training_pipeline.py"
    if errorlevel 1 (
        echo Camera/audio training pipeline failed.
        echo.
        pause
        exit /b 1
    )
    echo.
    pause
    exit /b %ERRORLEVEL%
)


if /I "%~1"=="train" (
    "%PYTHON_EXE%" %PYTHON_ARGS% "%ANALYZER_ROOT%training_pipeline.py"
    if errorlevel 1 (
        echo Camera/audio training pipeline failed.
        echo.
        pause
        exit /b 1
    )
    echo.
    pause
    exit /b %ERRORLEVEL%
)

if /I "%~1"=="gpu-doctor" (
    "%PYTHON_EXE%" %PYTHON_ARGS% "%CAMERA_ROOT%motion detector\verify_gpu_assist.py"
    echo.
    pause
    exit /b %ERRORLEVEL%
)

if /I "%~1"=="prepare-gpu-wheel" (
    "%PYTHON_EXE%" %PYTHON_ARGS% "%CAMERA_ROOT%motion detector\prepare_cuda_opencv_wheel.py"
    echo.
    pause
    exit /b %ERRORLEVEL%
)

if /I "%~1"=="install-gpu" (
    echo Current Python runtime:
    "%PYTHON_EXE%" %PYTHON_ARGS% -c "import sys; print(sys.executable); print(sys.version.replace(chr(10), ' '))"
    echo.
    echo Installing DirectML GPU provider first.
    "%PYTHON_EXE%" %PYTHON_ARGS% -m pip install -r "%CAMERA_ROOT%camera input\requirements-gpu.txt"
    if not errorlevel 1 (
        "%PYTHON_EXE%" %PYTHON_ARGS% "%CAMERA_ROOT%motion detector\verify_gpu_assist.py" --require-gpu
        if not errorlevel 1 (
            echo.
            echo DirectML GPU dependency install finished.
            pause
            exit /b 0
        )
        echo DirectML was installed but no GPU provider is ready. Trying advanced CUDA OpenCV wheel path if prepared.
    ) else (
        echo DirectML dependency install failed. Trying advanced CUDA OpenCV wheel path if prepared.
    )

    if not defined OPENCV_CUDA_WHEEL if exist "%CAMERA_ROOT%camera input\opencv_cuda_wheel.cmd" call "%CAMERA_ROOT%camera input\opencv_cuda_wheel.cmd"
    if not defined OPENCV_CUDA_WHEEL (
        echo Advanced CUDA OpenCV wheel is not prepared.
        echo CPU OpenCV fallback will be installed so the camera interface keeps working.
        echo To enable manual CUDA OpenCV assist later:
        echo   set OPENCV_CUDA_WHEEL_SOURCE=C:\path\to\opencv_cuda.whl
        echo   CameraInterface.cmd prepare-gpu-wheel
        echo   CameraInterface.cmd install-gpu
        echo.
        "%PYTHON_EXE%" %PYTHON_ARGS% -m pip install -r "%CAMERA_ROOT%camera input\requirements.txt"
        "%PYTHON_EXE%" %PYTHON_ARGS% "%CAMERA_ROOT%motion detector\verify_gpu_assist.py"
        echo.
        echo CPU fallback is ready.
        pause
        exit /b 0
    )
    if not exist "%OPENCV_CUDA_WHEEL%" (
        echo OPENCV_CUDA_WHEEL does not point to an existing file:
        echo %OPENCV_CUDA_WHEEL%
        echo CPU OpenCV fallback will be installed so the camera interface keeps working.
        "%PYTHON_EXE%" %PYTHON_ARGS% -m pip install -r "%CAMERA_ROOT%camera input\requirements.txt"
        pause
        exit /b 0
    )
    "%PYTHON_EXE%" %PYTHON_ARGS% "%CAMERA_ROOT%motion detector\prepare_cuda_opencv_wheel.py" --source "%OPENCV_CUDA_WHEEL%" --validate-only
    if errorlevel 1 (
        echo CUDA OpenCV wheel validation failed.
        echo CPU OpenCV fallback will be installed so the camera interface keeps working.
        "%PYTHON_EXE%" %PYTHON_ARGS% -m pip install -r "%CAMERA_ROOT%camera input\requirements.txt"
        pause
        exit /b 0
    )
    if /I not "%CAMERA_INTERFACE_ALLOW_OPENCV_UNINSTALL%"=="1" (
        echo Refusing to uninstall OpenCV packages without explicit opt-in.
        echo Set CAMERA_INTERFACE_ALLOW_OPENCV_UNINSTALL=1 and rerun CameraInterface.cmd install-gpu only after recording the current Python package state.
        echo CPU OpenCV fallback will be installed so the camera interface keeps working.
        "%PYTHON_EXE%" %PYTHON_ARGS% -m pip install -r "%CAMERA_ROOT%camera input\requirements.txt"
        "%PYTHON_EXE%" %PYTHON_ARGS% "%CAMERA_ROOT%motion detector\verify_gpu_assist.py"
        pause
        exit /b 0
    )
    "%PYTHON_EXE%" %PYTHON_ARGS% -m pip freeze
    "%PYTHON_EXE%" %PYTHON_ARGS% -m pip uninstall -y opencv-python opencv-contrib-python opencv-python-headless
    "%PYTHON_EXE%" %PYTHON_ARGS% -m pip install "%OPENCV_CUDA_WHEEL%"
    if errorlevel 1 (
        echo CUDA-enabled OpenCV wheel install failed.
        echo Restoring CPU OpenCV fallback.
        "%PYTHON_EXE%" %PYTHON_ARGS% -m pip install -r "%CAMERA_ROOT%camera input\requirements.txt"
        pause
        exit /b 1
    )
    "%PYTHON_EXE%" %PYTHON_ARGS% "%CAMERA_ROOT%motion detector\verify_gpu_assist.py" --require-gpu
    if errorlevel 1 (
        echo CUDA OpenCV was installed but GPU assist is not ready on this PC.
        echo Restoring CPU OpenCV fallback so the camera interface keeps working.
        "%PYTHON_EXE%" %PYTHON_ARGS% -m pip install -r "%CAMERA_ROOT%camera input\requirements.txt"
        "%PYTHON_EXE%" %PYTHON_ARGS% "%CAMERA_ROOT%motion detector\verify_gpu_assist.py"
        pause
        exit /b 0
    )
    echo.
    echo GPU dependency install finished.
    pause
    exit /b %ERRORLEVEL%
)

if /I "%~1"=="motion" set "APP_ARGS=motion"

if /I "%~1"=="run-foreground" (
    shift
    "%PYTHON_EXE%" %PYTHON_ARGS% "%CAMERA_ROOT%camera input\desktop_camera_app.py" %2 %3 %4 %5 %6 %7 %8 %9
    exit /b %ERRORLEVEL%
)

start "Camera Interface" "%PYTHON_EXE%" %PYTHON_ARGS% "%CAMERA_ROOT%camera input\desktop_camera_app.py" %APP_ARGS%
exit /b 0










