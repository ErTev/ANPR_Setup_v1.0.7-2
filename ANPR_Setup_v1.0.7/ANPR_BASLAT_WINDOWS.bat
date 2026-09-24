@echo off
setlocal EnableExtensions
chcp 65001 >nul
title ANPR Tasinabilir Baslat
cd /d "%~dp0"
if not exist ".\installer\windows\start_anpr_windows.ps1" (
  echo start_anpr_windows.ps1 was not found.
  pause
  exit /b 1
)
set "POWERSHELL=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
if not exist "%POWERSHELL%" set "POWERSHELL=powershell.exe"
"%POWERSHELL%" -NoLogo -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File ".\installer\windows\start_anpr_windows.ps1"
set "ANPR_EXIT_CODE=%ERRORLEVEL%"
exit /b %ANPR_EXIT_CODE%
