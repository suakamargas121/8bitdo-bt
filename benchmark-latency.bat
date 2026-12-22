@echo off
setlocal EnableExtensions DisableDelayedExpansion
chcp 65001 >nul
title 8BitDo Ultimate 2C Wireless: Latency ^& Polling Benchmark
cd /d "%~dp0"

set "SHOULD_PAUSE=1"
if /i "%NO_PAUSE%"=="1" set "SHOULD_PAUSE="
set "FIRST_ARG=%~1"
if defined FIRST_ARG set "SHOULD_PAUSE="

echo ========================================================
echo  8BitDo Ultimate 2C Wireless: Latency Benchmark
echo ========================================================
echo.

set "PY_CMD="

for %%P in ("py -3.12" "py -3" "py" "python" "python3") do (
    if not defined PY_CMD (
        %%~P -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
        if not errorlevel 1 (
            set "PY_CMD=%%~P"
        )
    )
)

if not defined PY_CMD (
    echo [!] ERROR: Python 3.10+ not found in PATH.
    echo     Install Python 3.12+ from python.org and re-run.
    if defined SHOULD_PAUSE pause
    exit /b 1
)

if not exist "%~dp0benchmark_latency.py" (
    echo [!] ERROR: benchmark_latency.py not found in "%~dp0".
    if defined SHOULD_PAUSE pause
    exit /b 1
)

%PY_CMD% "%~dp0benchmark_latency.py" %*
set "EXIT_CODE=%ERRORLEVEL%"

if %EXIT_CODE% neq 0 (
    echo.
    echo [*] Benchmark exited with code %EXIT_CODE%.
)

echo.
if defined SHOULD_PAUSE pause
exit /b %EXIT_CODE%
