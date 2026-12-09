@echo off
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\restart-shop.ps1" %*
set "result=%errorlevel%"
pause
exit /b %result%
