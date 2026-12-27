@echo off
setlocal EnableExtensions

echo ==================================================================
echo  8BitDo Ultimate 2C Wireless: XInput Bluetooth Firmware Flasher
echo ==================================================================
echo.

set "PY_CMD="
set "HAS_HID="

for %%P in ("py -3.12" "py -3" "python" "python3") do (
    if not defined PY_CMD (
        %%~P -c "import sys; assert sys.version_info >= (3, 10)" >nul 2>nul
        if not errorlevel 1 (
            %%~P -c "import hid; assert hasattr(hid, 'device')" >nul 2>nul
            if not errorlevel 1 (
                set "PY_CMD=%%~P"
                set "HAS_HID=1"
            )
        )
    )
)

if not defined PY_CMD (
    for %%P in ("py -3.12" "py -3" "python" "python3") do (
        if not defined PY_CMD (
            %%~P -c "import sys; assert sys.version_info >= (3, 10)" >nul 2>nul
            if not errorlevel 1 (
                set "PY_CMD=%%~P"
            )
        )
    )
)

if not defined PY_CMD (
    echo [!] ERROR: Python 3.10+ was not found in PATH.
    echo Please install Python 3.10+ from python.org or Microsoft Store.
    if /i not "%NO_PAUSE%"=="1" pause
    exit /b 1
)

if not defined HAS_HID (
    echo [*] Installing pinned dependencies from requirements.txt using %PY_CMD%...
    %PY_CMD% -m pip install -r "%~dp0requirements.txt"
    if errorlevel 1 (
        echo [!] ERROR: Failed to install dependencies. Run manually:
        echo     %PY_CMD% -m pip install -r "%~dp0requirements.txt"
        if /i not "%NO_PAUSE%"=="1" pause
        exit /b 1
    )
    %PY_CMD% -c "import hid; assert hasattr(hid, 'device')" >nul 2>nul
    if errorlevel 1 (
        echo [!] ERROR: 'hidapi' did not provide hid.device. Check for conflicting 'hid' package.
        if /i not "%NO_PAUSE%"=="1" pause
        exit /b 1
    )
)

%PY_CMD% "%~dp0flash_ultimate2c.py" %*
set "EXIT_CODE=%errorlevel%"

if %EXIT_CODE% neq 0 (
    echo.
    echo [*] Command finished with code %EXIT_CODE%.
)

if /i not "%NO_PAUSE%"=="1" pause
exit /b %EXIT_CODE%
