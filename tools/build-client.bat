@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0\.."

set "CSC=%WINDIR%\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if not exist "%CSC%" set "CSC=%WINDIR%\Microsoft.NET\Framework\v4.0.30319\csc.exe"
if not exist "%CSC%" (
  echo [错误] 找不到 .NET Framework 4.x 的 C# 编译器 csc.exe。
  echo 请安装 .NET Framework 4.8 后重试。
  pause
  exit /b 1
)

if not exist "dist" mkdir "dist"
echo 正在编译 AstroBridge.exe ...
"%CSC%" /nologo /target:winexe /platform:anycpu /optimize+ /out:"dist\AstroBridge.exe" /reference:System.Windows.Forms.dll /reference:System.Drawing.dll "client\AstroBridge.cs"
if errorlevel 1 (
  echo [错误] 编译失败。
  pause
  exit /b 1
)
for %%F in ("dist\AstroBridge.exe") do echo 已生成 dist\AstroBridge.exe  ^(%%~zF 字节^)
pause
