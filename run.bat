@echo off
setlocal
cd /d "%~dp0"

if not exist "%~dp0app.py" goto :missing_app
if not exist "%~dp0.venv\Scripts\python.exe" goto :missing_venv

if exist "%~dp0combined-ca.pem" set "SSL_CERT_FILE=%~dp0combined-ca.pem"
if exist "%~dp0combined-ca.pem" set "REQUESTS_CA_BUNDLE=%~dp0combined-ca.pem"
if exist "%~dp0combined-ca.pem" set "CURL_CA_BUNDLE=%~dp0combined-ca.pem"

echo Starting GrabFood Menu Scraper in your browser...
echo (Keep this black window open while using the app.)
echo.
"%~dp0.venv\Scripts\python.exe" -m streamlit run "%~dp0app.py" --server.headless false
if errorlevel 1 goto :app_failed
endlocal
exit /b 0

:missing_app
echo [ERROR] app.py not found in "%~dp0"
pause
endlocal
exit /b 1

:missing_venv
echo [ERROR] Setup has not been completed yet.
echo Please double-click setup.bat first.
pause
endlocal
exit /b 1

:app_failed
echo.
echo [ERROR] Streamlit exited with an error.
pause
endlocal
exit /b 1