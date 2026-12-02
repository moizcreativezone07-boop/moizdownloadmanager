@echo off
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install_protocol.ps1"
if errorlevel 1 echo Protocol registration failed. Try running PowerShell as your user and inspect the error above.
pause
