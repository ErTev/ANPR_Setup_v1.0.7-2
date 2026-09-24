@echo off
setlocal EnableExtensions
chcp 65001 >nul
title ANPR Tasinabilir Sistem
cd /d "%~dp0"

if not exist ".\ANPR_BASLAT_WINDOWS.bat" (
  echo HATA: ANPR_BASLAT_WINDOWS.bat bulunamadi.
  echo ZIP dosyasini tamamen cikartip yeniden deneyin.
  pause
  exit /b 1
)

call ".\ANPR_BASLAT_WINDOWS.bat"
exit /b %ERRORLEVEL%
