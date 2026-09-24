@echo off
setlocal EnableExtensions
chcp 65001 >nul
title ANPR Canli Hiz Olcumu
cd /d "%~dp0"

set "ANPR_BENCH_PYTHON=C:\ANPR_SYSTEM\.venv\Scripts\python.exe"
if not exist "%ANPR_BENCH_PYTHON%" (
  echo C:\ANPR_SYSTEM altindaki ANPR Python ortami bulunamadi.
  echo Once ana ANPR sisteminin kurulumunu tamamlayin.
  pause
  exit /b 2
)

"%ANPR_BENCH_PYTHON%" "%~dp0gui_app.py"
set "ANPR_BENCH_EXIT=%ERRORLEVEL%"
if not "%ANPR_BENCH_EXIT%"=="0" pause
exit /b %ANPR_BENCH_EXIT%
