@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

SET "NGINX_PATH=C:\nginx"
SET "START_DIR=%CD%"
SET "COMPOSE_PROD=docker compose -f docker-compose.yml -f docker-compose.prod.yml"

echo ========================================
echo    LIFESPAN.INK LAUNCHER
echo ========================================
echo.

REM ################################################################
REM #  TTS ENGINE SELECTION
REM ################################################################

echo  TTS Engine:
echo    [1] Docker TTS    -- Orpheus inside container  (WSL2 GPU, ~3-4x RTF)
echo    [2] Windows TTS   -- Orpheus on host GPU        (native,  ~1.2x RTF)
echo.
choice /C 12 /M "Select TTS engine"
set "TTS_CHOICE=%ERRORLEVEL%"
echo.

IF "%TTS_CHOICE%"=="2" goto :windows_tts

REM --- Docker TTS (default) ---
SET "TTS_SERVER_EXTERNAL=0"
SET "TTS_SERVER_URL=http://localhost:8080"
echo    Docker TTS  (+GGML_CUDA_FORCE_MMQ, Orpheus in container)
echo.
goto :mode_select

REM --- Windows TTS ---
:windows_tts
SET "TTS_SERVER_EXTERNAL=1"
SET "TTS_SERVER_URL=http://host.docker.internal:8080"
echo    Windows TTS  (Orpheus on host GPU)

if not exist "%START_DIR%\backend\.venv\Scripts\python.exe" (
    echo.
    echo    ERROR: backend\.venv not found. Run the project setup first.
    echo.
    pause
    goto :eof
)

echo.
call :ensure_orpheus
if errorlevel 1 (
    echo.
    echo    ERROR: Could not start Orpheus TTS. Check the Orpheus window for details.
    pause
    goto :eof
)
echo.


REM ################################################################
REM #  MODE SELECTION
REM ################################################################
:mode_select

REM --- HOUSEKEEPING ---
docker info >nul 2>&1
if not errorlevel 1 (
    echo Purging orphaned Docker data...
    docker image prune -f >nul 2>&1
    docker container prune -f >nul 2>&1
    echo Done.
)

echo.
echo    [1] Launch          -- use existing image
echo    [2] Smart rebuild   -- cached, only changed layers (fast)
echo    [3] Full rebuild    -- clear cache + rebuild all (10-20 min)
echo.
choice /C 123 /M "Select mode"
set "MODE=%ERRORLEVEL%"
echo.

IF "%MODE%"=="1" goto :launch
IF "%MODE%"=="2" goto :smart_rebuild
IF "%MODE%"=="3" goto :rebuild
echo Invalid selection.
pause
goto :eof


REM ################################################################
REM #  LAUNCH
REM ################################################################
:launch

echo    [P] Production   -- Docker + nginx
echo    [D] Development  -- hot reload, no nginx
echo.
choice /C PD /M "Select mode"
set "LAUNCH_MODE=%ERRORLEVEL%"
echo.

echo [1/4] Stopping existing services...

docker info >nul 2>&1
if not errorlevel 1 (
    choice /C YN /M "Delete volumes (purge user database)"
    if errorlevel 2 (
        echo    - Keeping volumes.
        docker compose down
    ) else (
        echo    - Deleting volumes.
        docker compose down -v
    )
    call :verify_stopped
)

echo    - Stopping nginx...
taskkill /F /IM nginx.exe 2>nul
timeout /t 2 /nobreak >nul
echo.

REM --- Dev mode: just start and done ---
IF "%LAUNCH_MODE%"=="2" goto :launch_dev

REM --- Production: build frontend + start + nginx ---
echo [2/4] Rebuilding Frontend (Vite)...

choice /C YN /M "Build with sourcemaps for debugging"
if errorlevel 2 (
    set "VITE_SOURCEMAP=false"
    echo    - Production build (minified)
) else (
    set "VITE_SOURCEMAP=true"
    echo    - Debug build (sourcemaps)
)

if exist "frontend\node_modules\.vite" rd /s /q "frontend\node_modules\.vite" >nul 2>&1
if exist "frontend\dist" rd /s /q "frontend\dist" >nul 2>&1

echo    - Installing npm dependencies...
cd /d "frontend"
call npm install
echo    - Running npm build...
call npm run build
IF %ERRORLEVEL% NEQ 0 (
    echo    BUILD FAILED - aborting.
    pause
    exit /b %ERRORLEVEL%
)
echo    - Build successful.
cd /d "%START_DIR%"
echo.

echo [3/4] Starting Docker (production: no reload, 1 worker)...
%COMPOSE_PROD% up -d --no-build
echo    - Docker services started.

start powershell -NoExit -NoProfile -Command "$k='[DllImport(\"kernel32.dll\",SetLastError=true)]public static extern IntPtr GetStdHandle(int n);[DllImport(\"kernel32.dll\",SetLastError=true)]public static extern bool GetConsoleMode(IntPtr h,out int m);[DllImport(\"kernel32.dll\",SetLastError=true)]public static extern bool SetConsoleMode(IntPtr h,int m);';Add-Type -MemberDefinition $k -Name VT -Namespace Win32;$h=[Win32.VT]::GetStdHandle(-11);$m=0;[Win32.VT]::GetConsoleMode($h,[ref]$m);[Win32.VT]::SetConsoleMode($h,$m -bor 4);$Host.UI.RawUI.BackgroundColor='Black';$Host.UI.RawUI.ForegroundColor='White';Clear-Host;cd '%~dp0';Write-Host 'Waiting for containers...';Start-Sleep -Seconds 10;Write-Host 'Docker Logs';Write-Host '===========';docker compose logs -f 2>&1;Write-Host '--- Log stream ended ---';pause"
echo    - Log terminal opened  (VT processing + black background enabled).
echo.

echo [4/4] Starting Nginx...
cd /d "%NGINX_PATH%"
if exist "cache" (
    rd /s /q "cache" >nul 2>&1
    mkdir "cache"
)
taskkill /F /IM nginx.exe 2>nul >nul
nginx.exe -t
IF %ERRORLEVEL% NEQ 0 (
    echo    NGINX CONFIG ERROR - aborting.
    pause
    exit /b 1
)
start nginx
echo    - Nginx started.
echo.

echo ========================================
echo    LIFESPAN.INK IS LIVE
echo ========================================
echo.
echo    Site:     https://lifespan.ink
echo    Backend:  http://localhost:8002
echo    API docs: http://localhost:8002/docs
echo.
cd /d "%START_DIR%"
timeout /t 3 /nobreak >nul
start https://lifespan.ink
pause
goto :eof


REM ################################################################
REM #  LAUNCH DEV — hot reload, no nginx, no frontend build
REM ################################################################
:launch_dev

echo [2/4] Starting Docker dev stack (hot reload)...
echo    Backend:  --reload
echo    Frontend: Vite HMR
echo.
docker compose up -d db redis backend frontend
echo    - Services started.

start powershell -NoExit -NoProfile -Command "$k='[DllImport(\"kernel32.dll\",SetLastError=true)]public static extern IntPtr GetStdHandle(int n);[DllImport(\"kernel32.dll\",SetLastError=true)]public static extern bool GetConsoleMode(IntPtr h,out int m);[DllImport(\"kernel32.dll\",SetLastError=true)]public static extern bool SetConsoleMode(IntPtr h,int m);';Add-Type -MemberDefinition $k -Name VT -Namespace Win32;$h=[Win32.VT]::GetStdHandle(-11);$m=0;[Win32.VT]::GetConsoleMode($h,[ref]$m);[Win32.VT]::SetConsoleMode($h,$m -bor 4);$Host.UI.RawUI.BackgroundColor='Black';$Host.UI.RawUI.ForegroundColor='White';Clear-Host;cd '%~dp0';Write-Host 'Waiting for dev stack...';Start-Sleep -Seconds 5;Write-Host 'Docker Logs (dev)';Write-Host '=================';docker compose logs -f 2>&1;Write-Host '--- Log stream ended ---';pause"
echo    - Log terminal opened.
echo.

echo ========================================
echo    LIFESPAN DEV IS LIVE
echo ========================================
echo.
echo    Frontend: http://localhost:5173
echo    Backend:  http://localhost:8002
echo    API docs: http://localhost:8002/docs
echo.
timeout /t 6 /nobreak >nul
start http://localhost:5173
pause
goto :eof


REM ################################################################
REM #  SMART REBUILD — cached, only changed layers (fast)
REM ################################################################
:smart_rebuild

echo ========================================
echo    SMART REBUILD (cached)
echo ========================================
echo.
echo [1/3] Stopping containers...
docker compose down
call :verify_stopped
echo.

echo [2/3] Rebuilding backend (using cache)...
echo    Only changed layers will rebuild.
echo    Watch for errors:
echo    -----------------------------------------------------------
docker compose build backend
IF %ERRORLEVEL% NEQ 0 (
    echo.
    echo    BUILD FAILED! Check the errors above.
    pause
    exit /b 1
)
echo    -----------------------------------------------------------
echo    - Build successful!
echo.

echo [3/3] Starting everything...
docker compose up -d
echo    - Containers started.
echo.

echo ========================================
echo    Watching logs (Ctrl+C to stop)
echo ========================================
echo.
echo    GPU indicators:
echo      - "llama-cpp-python GPU support: CONFIRMED"
echo      - "engine loaded in ~3s" (CPU = 30s+)
echo      - "TTS-Perf: rtf=X.XXx" (target: Docker~3x, Windows~1.2x)
echo.
docker compose logs -f backend
pause
goto :eof


REM ################################################################
REM #  FULL REBUILD — no cache, everything from scratch
REM ################################################################
:rebuild

echo ========================================
echo    FULL REBUILD (no cache — 10-20 min)
echo ========================================
echo.
echo [1/4] Stopping everything...
docker compose down
call :verify_stopped
taskkill /F /IM nginx.exe 2>nul
echo    - All stopped.
echo.

echo [2/4] Clearing Docker build cache...
docker image prune -a -f 2>nul
echo    - Cache cleared.
echo.

echo [3/4] Rebuilding backend (no cache - 10-20 min)...
echo    Watch for errors:
echo    -----------------------------------------------------------
docker compose build --no-cache backend
IF %ERRORLEVEL% NEQ 0 (
    echo.
    echo    BUILD FAILED! Check the errors above.
    pause
    exit /b 1
)
echo    -----------------------------------------------------------
echo    - Build successful!
echo.

echo [4/4] Starting everything...
docker compose up -d
echo    - Containers started.
echo.

echo ========================================
echo    Watching logs (Ctrl+C to stop)
echo ========================================
echo.
echo    GPU indicators:
echo      - "llama-cpp-python GPU support: CONFIRMED"
echo      - "engine loaded in ~3s" (CPU = 30s+)
echo      - "TTS-Perf: rtf=X.XXx" (target: Docker~3x, Windows~1.2x)
echo.
docker compose logs -f backend
pause
goto :eof


REM ################################################################
REM #  VERIFY STOPPED — confirm no containers remain after down
REM ################################################################
:verify_stopped
set "_ORPHAN_FOUND=0"
for /f "tokens=*" %%c in ('docker compose ps -q 2^>nul') do (
    set "_ORPHAN_FOUND=1"
    echo    WARNING: Container %%c still running. Force-removing...
    docker rm -f %%c >nul 2>&1
)
if "%_ORPHAN_FOUND%"=="1" (
    echo    WARNING: Orphans removed. Restart Docker Desktop if this recurs.
) else (
    echo    - Shutdown verified ^(0 containers^).
)
exit /b 0


REM ################################################################
REM #  ENSURE ORPHEUS — start Windows-native TTS if not running
REM ################################################################
:ensure_orpheus

    powershell -NoProfile -Command "if (Get-NetTCPConnection -LocalPort 8080 -State Listen -ErrorAction SilentlyContinue) { exit 0 } else { exit 1 }" >nul 2>&1
    if not errorlevel 1 (
        echo    Orpheus already running on port 8080.
        exit /b 0
    )

    echo    Starting Orpheus TTS on Windows GPU...
    start "Orpheus TTS (Windows GPU)" cmd /k "%START_DIR%\start_tts_server.bat"

    echo    Waiting for Orpheus to load  (GPU models take ~15s)...
    set /a _ATTEMPTS=0

:_orpheus_poll
    set /a _ATTEMPTS+=1
    if %_ATTEMPTS% GTR 60 (
        echo.
        echo    TIMEOUT: Orpheus not ready after 120s.
        exit /b 1
    )
    timeout /t 2 /nobreak >nul
    powershell -NoProfile -Command "try { $r = Invoke-WebRequest -Uri 'http://localhost:8080/health' -TimeoutSec 1 -UseBasicParsing; if (($r.Content | ConvertFrom-Json).status -eq 'ok') { exit 0 } else { exit 1 } } catch { exit 1 }" >nul 2>&1
    if errorlevel 1 goto :_orpheus_poll

    echo    Orpheus ready!
    exit /b 0
