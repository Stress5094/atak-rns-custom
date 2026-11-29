@echo off
setlocal
title Tracker Flasher
cd /d "%~dp0"

set "PY="
where py >nul 2>&1 && set "PY=py -3"
if not defined PY (
  where python >nul 2>&1 && set "PY=python"
)
if not defined PY (
  echo.
  echo Python 3 was not found.
  echo Install it from https://www.python.org/downloads/ and tick
  echo "Add python.exe to PATH", then run this file again.
  echo.
  pause
  exit /b 1
)

%PY% -c "import serial" >nul 2>&1
if errorlevel 1 (
  echo Installing pyserial...
  %PY% -m pip install --user pyserial
  if errorlevel 1 (
    echo.
    echo Could not install pyserial. Run this by hand:
    echo     %PY% -m pip install pyserial
    echo.
    pause
    exit /b 1
  )
)

%PY% "%~dp0flash_web.py"
if errorlevel 1 pause
