@echo off
:: Starts Orpheus TTS server natively on Windows.
:: Uses the project's existing backend\.venv (llama-cpp-python must have CUDA support).
:: Docker calls it via host.docker.internal:8080, eliminating WSL2 GPU overhead.
::
:: If llama-cpp-python reports CUDA support: False, reinstall with CUDA:
::   set CMAKE_ARGS=-DGGML_CUDA=on -DCMAKE_CUDA_ARCHITECTURES=75
::   set FORCE_CMAKE=1
::   backend\.venv\Scripts\pip install llama-cpp-python==0.3.22 --no-binary llama-cpp-python --force-reinstall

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
echo    Port:        8080
echo    Workers:     2
echo.

set "PYTHONPATH=%LIFESPAN_BACKEND%"
set TTS_QUALITY=AVERAGE
set TTS_NUM_WORKERS=2
set GGML_CUDA_FORCE_MMQ=1

"%PYTHON_BIN%" "%LIFESPAN_BACKEND%\orpheus\tts_server_orpheus.py"

echo.
echo Server exited. Press any key to close.
pause >nul
