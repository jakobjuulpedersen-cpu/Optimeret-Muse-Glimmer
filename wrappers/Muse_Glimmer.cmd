@echo off
setlocal
set "MUSE_HOME=%~dp0..\.."
for %%I in ("%MUSE_HOME%") do set "MUSE_HOME=%%~fI"
if exist "%MUSE_HOME%\app\.venv\Scripts\python.exe" (
  "%MUSE_HOME%\app\.venv\Scripts\python.exe" "%MUSE_HOME%\app\cli.py" %*
  exit /b %ERRORLEVEL%
)
echo [Muse_Glimmer] Mangler Python-venv i "%MUSE_HOME%\app\.venv". Koer install.ps1 igen. 1>&2
exit /b 1
