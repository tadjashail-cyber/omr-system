@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title HFCFI OMR - HTTPS setup

where mkcert >nul 2>nul
if errorlevel 1 (
  echo.
  echo Hindi makita ang mkcert.
  echo I-install muna ang mkcert sa Windows, halimbawa:
  echo   winget install FiloSottile.mkcert
  echo Isara at buksan muli ang terminal pagkatapos, saka patakbuhin ulit ito.
  echo.
  pause
  exit /b 1
)

set "IP="
for /f "tokens=2 delims=:" %%a in ('ipconfig ^| findstr /c:"IPv4"') do if not defined IP set "IP=%%a"
if defined IP set "IP=%IP: =%"
if not defined IP set "IP=127.0.0.1"
echo Detected phone-facing IPv4 address: %IP%
set /p "OMRIP=Enter the laptop Wi-Fi IPv4 (or press Enter to use detected): "
if defined OMRIP set "IP=%OMRIP%"

if not exist certs mkdir certs
mkcert -install
if errorlevel 1 goto :failed
mkcert -cert-file certs\omr-cert.pem -key-file certs\omr-key.pem localhost 127.0.0.1 ::1 %IP%
if errorlevel 1 goto :failed
for /f "delims=" %%a in ('mkcert -CAROOT') do set "CAROOT=%%a"
if exist "%CAROOT%\rootCA.pem" copy /y "%CAROOT%\rootCA.pem" certs\rootCA.pem >nul
if not exist certs\rootCA.pem goto :failed
>certs\phone-ip.txt echo %IP%

echo.
echo HTTPS certificate created.
echo Laptop URL : https://localhost:8000
echo Phone URL  : https://%IP%:8000
echo.
echo IMPORTANT - one-time phone setup, per phone:
echo 1. Transfer certs\rootCA.pem to the phone (NEVER copy rootCA-key.pem).
echo 2. Install rootCA.pem as a CA certificate in the phone's security settings.
echo 3. Reopen the phone URL above and allow Camera when Chrome asks.
echo 4. Keep the laptop and phone on the same Wi-Fi.
echo.
echo No Chrome Flags are needed. Keep certs\omr-key.pem private.
echo If the laptop IP changes, run this setup again and reinstall the updated rootCA only if it changed.
echo.
pause
exit /b 0

:failed
echo HTTPS setup failed. Check mkcert installation and Windows permissions.
pause
exit /b 1
