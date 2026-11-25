@echo off
setlocal
chcp 65001 >nul
title 8BitDo Ultimate 2C Wireless: Latency ^& Polling Benchmark
cd /d "%~dp0"

echo ========================================================
echo  8BitDo Ultimate 2C Wireless: Latency Benchmark
echo ========================================================
echo.

set "PY_CMD="

where py >nul 2>nul
if %ERRORLEVEL% equ 0 (
    py -3.12 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
    if %ERRORLEVEL% equ 0 (
        set "PY_CMD=py -3.12"
    ) else (
        py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
        if %ERRORLEVEL% equ 0 (
            set "PY_CMD=py -3"
        ) else (
            py -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
            if %ERRORLEVEL% equ 0 (
                set "PY_CMD=py"
            )
        )
    )
)

if not defined PY_CMD (
    where python >nul 2>nul
    if %ERRORLEVEL% equ 0 (
        python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
        if %ERRORLEVEL% equ 0 (
            set "PY_CMD=python"
        )
    )
)

if not defined PY_CMD (
    echo [!] ERROR: Python 3.10+ not found in PATH.
    echo     Install Python 3.12+ from python.org and re-run.
    if "%~1"=="" pause
    exit /b 1
)

if not exist "%~dp0benchmark_latency.py" (
    echo [!] ERROR: benchmark_latency.py not found in "%~dp0".
    if "%~1"=="" pause
    exit /b 1
)

%PY_CMD% "%~dp0benchmark_latency.py" %*
set "EXIT_CODE=%ERRORLEVEL%"

if %EXIT_CODE% neq 0 (
    echo.
    echo [*] Benchmark exited with code %EXIT_CODE%.
)

echo.
if "%~1"=="" pause
exit /b %EXIT_CODE%
