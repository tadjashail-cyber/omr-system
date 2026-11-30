@echo off
setlocal
title HFCFI OMR System (huwag isara habang ginagamit)
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
set PORT=8000

rem ---- 1. Hanapin ang Python ----
set "PY="
where py >nul 2>nul && set "PY=py"
if not defined PY (
    where python >nul 2>nul && set "PY=python"
)
if not defined PY goto :nopython
%PY% --version >nul 2>nul
if errorlevel 1 goto :nopython

rem ---- 1b. Database (Neon) ----
if not defined DATABASE_URL (
    echo HINDI NAKA-SET ANG DATABASE_URL. Ilagay muna ang Neon connection string:
    echo     set DATABASE_URL=postgresql://user:password@host/dbname?sslmode=require
    pause >nul
    exit /b 1
)
rem ---- 2. I-install ang kulang na packages (isang beses lang) ----
%PY% -c "import flask, cv2, numpy, reportlab, openpyxl, waitress, psycopg2" >nul 2>nul
if errorlevel 1 (
    echo Ini-install ang mga kailangan ng system. Isang beses lang ito at kailangan ng internet...
    echo.
    %PY% -m pip install -r requirements.txt
    %PY% -c "import flask, cv2, numpy, reportlab, openpyxl, waitress, psycopg2" >nul 2>nul
    if errorlevel 1 goto :installfail
)

rem ---- 3. Hanapin ang IP ng laptop para sa phone ----
set "IP="
for /f "tokens=2 delims=:" %%a in ('ipconfig ^| findstr /c:"IPv4"') do if not defined IP set "IP=%%a"
if defined IP set "IP=%IP: =%"
if not defined IP set "IP=IP-NG-LAPTOP"
if exist certs\phone-ip.txt set /p IP=<certs\phone-ip.txt

echo.
if exist certs\omr-cert.pem if exist certs\omr-key.pem goto :secure

echo ============================================================
echo  HFCFI OMR System - tumatakbo na. HUWAG isara ang window na ito.
echo ============================================================
echo  Laptop : http://127.0.0.1:%PORT%  (camera works on localhost)
echo  Phone  : HTTP lang - camera blocked by Chrome security.
echo  Para camera sa phone nang walang Chrome Flags:
echo  patakbuhin muna ang setup-https.bat at sundin ang one-time CA setup.
echo  Para tumigil: isara ang window na ito o pindutin ang Ctrl+C.
echo ============================================================
echo.
start "" /min cmd /c "ping -n 4 127.0.0.1 >nul && start http://127.0.0.1:%PORT%"
%PY% -m waitress --host=0.0.0.0 --port=%PORT% app:app
goto :stopped

:secure
set OMR_HTTPS=1
set OMR_SSL_CERT=%CD%\certs\omr-cert.pem
set OMR_SSL_KEY=%CD%\certs\omr-key.pem
echo ============================================================
echo  HFCFI OMR System - HTTPS ENABLED. HUWAG isara ang window na ito.
echo ============================================================
echo  Laptop : https://localhost:%PORT%
echo  Phone  : https://%IP%:%PORT%  (same Wi-Fi)
echo  No Chrome Flags required. Phone must trust certs\rootCA.pem once.
echo  Allow Camera once when Chrome asks.
echo  Para tumigil: isara ang window na ito o pindutin ang Ctrl+C.
echo ============================================================
echo.
start "" /min cmd /c "ping -n 4 127.0.0.1 >nul && start https://localhost:%PORT%"
%PY% app.py

:stopped
echo.
echo Tumigil ang system. Kung may error sa itaas, kunan ito ng screenshot.
echo Kung "address already in use": tumatakbo na ang system sa ibang window. Isara iyon muna.
pause >nul
exit /b 0

echo.
echo Tumigil ang system. Kung may error sa itaas, kunan ito ng screenshot.
echo Kung "address already in use": tumatakbo na ang system sa ibang window. Isara iyon muna.
pause >nul
exit /b 0

:nopython
echo.
echo HINDI NAKITA ANG PYTHON sa computer na ito.
echo 1. Pumunta sa https://www.python.org/downloads/ at i-install ang Python 3.12 o 3.13.
echo 2. Sa unang screen ng installer, lagyan ng check ang "Add python.exe to PATH".
echo 3. Pagkatapos, i-double-click ulit ang start-omr.bat.
echo.
pause >nul
exit /b 1

:installfail
echo.
echo HINDI NA-INSTALL ANG MGA KAILANGAN. Tiyaking may internet, tapos subukan ulit.
echo Kung Python 3.14 ang gamit at may error sa opencv, i-install ang Python 3.12 o 3.13.
echo.
pause >nul
exit /b 1
