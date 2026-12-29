@echo off
chcp 65001 >nul
cd /d "%~dp0"
title ASTRO // CONTROL

where python >nul 2>nul
if not errorlevel 1 (
  python app.py --open %*
  goto :end
)
where py >nul 2>nul
if not errorlevel 1 (
  py -3 app.py --open %*
  goto :end
)

echo.
echo [错误] 未找到 Python 3。
echo 请安装 Python 3.10 或更高版本，并勾选 "Add Python to PATH"。
echo 下载地址：https://www.python.org/downloads/
echo.
pause

:end
if errorlevel 1 pause
