@echo off
setlocal EnableExtensions DisableDelayedExpansion
title ANPR Windows Kurulum v1.0.7
color 0F

rem Her zaman BAT dosyasinin bulundugu klasorden calis.
pushd "%~dp0" 2>nul
if errorlevel 1 goto :folder_error

echo ==============================================
echo   ANPR Windows Kurulum / Guncelleme v1.0.7
echo ==============================================
echo.
echo Kurulum baslatiliyor. Bu pencereyi kapatmayin.
echo Calisan eski ANPR surumu kapatilacak ve yeni surum kurulacak.
echo Veritabani korunacak; diger eski surum dosyalari ve ayarlari tamamen temizlenecek.
echo.

if not exist "%~dp0installer\windows\install_windows.ps1" goto :missing_files

rem Windows PowerShell'i PATH bozuk olsa bile sistem klasorunden bul.
set "POWERSHELL=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
if not exist "%POWERSHELL%" set "POWERSHELL=powershell.exe"

rem Yonetici degilse ayni BAT'i guvenli bicimde yeniden ac.
rem Ilk konsol yukseltilmis konsolu beklemez; UAC onayindan sonra kapanir.
rem Boylece kurulum boyunca ekranda yalnizca yonetici konsolu kalir.
fltmc >nul 2>&1
if errorlevel 1 (
  echo Yonetici izni isteniyor...
  set "ANPR_SETUP_BAT=%~f0"
  rem BAT dosyasini dogrudan Start-Process'e vermek bazi Windows
  rem kurulumlarinda dosya iliskilendirmesi nedeniyle hic acilmiyor.
  rem Yonetici CMD'yi acip BAT'i onun icinde calistirmak daha guvenilir.
  "%POWERSHELL%" -NoLogo -NoProfile -ExecutionPolicy Bypass -Command "$a='/d /c call ""{0}""' -f $env:ANPR_SETUP_BAT; Start-Process -FilePath $env:ComSpec -ArgumentList $a -Verb RunAs | Out-Null"
  if errorlevel 1 goto :elevation_error
  popd
  exit /b 0
)

echo [ANPR] Yonetici izni tamam.
echo [ANPR] Cevrimdisi paket ve sistem denetimi basliyor...
echo.

"%POWERSHELL%" -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0installer\windows\install_windows.ps1"
set "SETUP_EXIT=%ERRORLEVEL%"
if not "%SETUP_EXIT%"=="0" goto :setup_error

echo.
echo ==============================================
echo   KURULUM TAMAMLANDI
echo ==============================================
echo Masaustundeki "Plaka Tespit Sistemi" kisayolunu kullanabilirsiniz.
echo.
popd
exit /b 0

:folder_error
echo HATA: Kurulum klasoru acilamadi.
goto :fatal

:missing_files
echo HATA: installer\windows\install_windows.ps1 bulunamadi.
echo ZIP dosyasini tamamen cikartip BAT dosyasini tekrar calistirin.
goto :fatal

:elevation_error
echo HATA: Yonetici yetkisi alinamadi. Kuruluma izin verip tekrar deneyin.
goto :fatal

:setup_error
echo.
echo HATA: Kurulum tamamlanamadi. Hata kodu: %SETUP_EXIT%
echo Yukaridaki son hata mesaji sorunun nedenini gosterir.

:fatal
echo.
pause
popd 2>nul
exit /b 1
