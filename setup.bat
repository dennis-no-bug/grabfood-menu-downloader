@echo off
setlocal EnableExtensions EnableDelayedExpansion
cd /d "%~dp0"

echo ============================================================
echo   GrabFood Menu Downloader - One-Click Setup
echo ============================================================
echo.

if not exist "%~dp0requirements.txt" (
    echo [ERROR] requirements.txt not found in "%~dp0"
    goto :fail
)

set "PYTHON_EXE="

where python >nul 2>&1
if not errorlevel 1 (
    set "PYTHON_EXE=python"
) else (
    where py >nul 2>&1
    if not errorlevel 1 (
        set "PYTHON_EXE=py -3"
    )
)

if not defined PYTHON_EXE (
    echo Python was not found on this device.
    echo Attempting to download and install Python 3.13...
    echo.

    set "PY_INSTALLER=%TEMP%\python-3.13.2-amd64.exe"
    set "PY_URL=https://www.python.org/ftp/python/3.13.2/python-3.13.2-amd64.exe"

    curl.exe -L --fail --silent --show-error "%PY_URL%" -o "%PY_INSTALLER%"
    if errorlevel 1 (
        echo [ERROR] Could not download Python automatically.
        echo Please install Python 3.10-3.13 manually from https://www.python.org/downloads/windows/
        echo and make sure "Add python.exe to PATH" is checked, then run setup.bat again.
        goto :fail
    )

    echo Installing Python ^(this may take a minute^)...
    "%PY_INSTALLER%" /quiet InstallAllUsers=0 PrependPath=1 Include_test=0 Include_doc=0
    if errorlevel 1 (
        echo [WARN] Silent install exited with a code; checking if Python is usable anyway...
    )

    set "PATH=%LocalAppData%\Programs\Python\Python313;%LocalAppData%\Programs\Python\Python313\Scripts;%PATH%"

    if exist "%LocalAppData%\Programs\Python\Python313\python.exe" (
        set "PYTHON_EXE=%LocalAppData%\Programs\Python\Python313\python.exe"
    ) else (
        where python >nul 2>&1
        if not errorlevel 1 set "PYTHON_EXE=python"
    )

    if not defined PYTHON_EXE (
        echo [ERROR] Python installation did not complete. Please install Python manually and re-run setup.bat.
        goto :fail
    )
)

echo Using Python: %PYTHON_EXE%
%PYTHON_EXE% --version
if errorlevel 1 goto :fail

echo.
if not exist "%~dp0.venv\Scripts\python.exe" (
    echo Creating virtual environment in .venv...
    %PYTHON_EXE% -m venv "%~dp0.venv"
    if errorlevel 1 (
        echo [ERROR] Failed to create virtual environment.
        goto :fail
    )
) else (
    echo Virtual environment .venv already exists.
)

set "VENV_PY=%~dp0.venv\Scripts\python.exe"

echo.
echo Upgrading pip...
"%VENV_PY%" -m pip install --upgrade pip
if errorlevel 1 (
    echo [ERROR] Failed to upgrade pip.
    goto :fail
)

echo.
echo Installing required Python packages...
"%VENV_PY%" -m pip install -r "%~dp0requirements.txt"
if errorlevel 1 (
    echo [ERROR] Failed to install packages from requirements.txt.
    goto :fail
)

echo.
echo Installing Chromium browser for Playwright (first-time setup)...
"%VENV_PY%" -m playwright install chromium
if errorlevel 1 (
    echo [ERROR] Failed to install Playwright Chromium.
    goto :fail
)

echo.
echo ============================================================
echo   Setup completed successfully!
echo   You can now double-click run.bat to start the app.
echo ============================================================
pause
endlocal
exit /b 0

:fail
echo.
echo ============================================================
echo   Setup encountered an error. Please review the messages above.
echo ============================================================
pause
endlocal
exit /b 1