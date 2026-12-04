@echo off
:: Starts the Orpheus TTS server natively on Windows (set TTS_SERVER_EXTERNAL=true in .env so the
:: backend does not launch its own copy). Docker reaches it via host.docker.internal:<port of TTS_SERVER_URL>.
:: Every setting (TTS_QUALITY, TTS_NUM_WORKERS, TTS_SERVER_HOST, TTS_SERVER_TOKEN, TTS_CUDA_VISIBLE_DEVICES,
:: duration cap, sampling) comes from the repo-root .env via backend\core\config.py.
::
:: GPU: TTS_CUDA_VISIBLE_DEVICES (falls back to CUDA_VISIBLE_DEVICES) in PCI bus order,
:: e.g. 0 = Quadro P6000 (Pascal sm_61), 1 = Quadro RTX 6000 (Turing sm_75).
::
:: Host venv setup (backend\.venv). Order matters: numerical packages first, llama-cpp-python LAST.
::   backend\.venv\Scripts\python.exe -m pip install -r backend\requirements-base.txt
::   backend\.venv\Scripts\python.exe -m pip install --no-deps nvidia-cudnn-cu12==9.10.2.21
::     (cuDNN 9.26, pulled in by onnxruntime-gpu 1.26, fails every SNAC conv on sm_61 with
::      CUDNN_BACKEND_API_FAILED - reinstall this pin with --no-deps whenever pip upgrades it)
::   set CMAKE_ARGS=-DGGML_CUDA=on -DCMAKE_CUDA_ARCHITECTURES=61;75 -T cuda="C:/Program Files/NVIDIA GPU Computing Toolkit/CUDA/v12.5"
::   set FORCE_CMAKE=1
::   backend\.venv\Scripts\python.exe -m pip install llama-cpp-python==0.3.22 --no-binary llama-cpp-python --force-reinstall --no-deps --no-cache-dir

set "SCRIPT_DIR=%~dp0"
set "PYTHON_BIN=%SCRIPT_DIR%backend\.venv\Scripts\python.exe"
set "LIFESPAN_BACKEND=%SCRIPT_DIR%backend"

if not exist "%PYTHON_BIN%" (
    echo ERROR: backend\.venv not found at expected path.
    echo Expected: %PYTHON_BIN%
    pause
    exit /b 1
)

echo ========================================
echo    ORPHEUS TTS  ^(Windows native GPU^)
echo ========================================
echo.
echo    Voice cache: %LIFESPAN_BACKEND%\data\voice
echo    Settings:    %SCRIPT_DIR%.env
echo.

set "PYTHONPATH=%LIFESPAN_BACKEND%"
set CUDA_DEVICE_ORDER=PCI_BUS_ID
cd /d "%LIFESPAN_BACKEND%"

"%PYTHON_BIN%" "%LIFESPAN_BACKEND%\orpheus\tts_server_orpheus.py"

echo.
echo Server exited. Press any key to close.
pause >nul
