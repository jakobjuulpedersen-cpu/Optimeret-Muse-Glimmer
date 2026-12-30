@echo off
setlocal
cd /d "%~dp0"
echo === Muse Glimmer 1.5 Windows Installer ===
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
echo.
pause
