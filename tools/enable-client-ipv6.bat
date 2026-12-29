@echo off
chcp 65001 >nul
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0enable-client-ipv6.ps1"
echo.
pause
