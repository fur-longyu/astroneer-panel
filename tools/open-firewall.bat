@echo off
chcp 65001 >nul
setlocal
set "GAMEPORT=%~1"
if "%GAMEPORT%"=="" set "GAMEPORT=8777"
set "RCONPORT=%~2"
if "%RCONPORT%"=="" set "RCONPORT=39001"

net session >nul 2>&1
if errorlevel 1 (
  echo 正在请求管理员权限...
  powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%~f0' -ArgumentList '%GAMEPORT%','%RCONPORT%' -Verb RunAs"
  exit /b
)

echo 允许入站 UDP %GAMEPORT%（Astroneer 游戏流量）...
netsh advfirewall firewall delete rule name="Astroneer Dedicated Server UDP %GAMEPORT%" >nul 2>&1
netsh advfirewall firewall add rule name="Astroneer Dedicated Server UDP %GAMEPORT%" dir=in action=allow protocol=UDP localport=%GAMEPORT% profile=any >nul

echo 阻止公网访问 TCP %RCONPORT%（RCON 仅供本机面板使用）...
netsh advfirewall firewall delete rule name="Astroneer RCON Block %RCONPORT%" >nul 2>&1
netsh advfirewall firewall add rule name="Astroneer RCON Block %RCONPORT%" dir=in action=block protocol=TCP localport=%RCONPORT% profile=any >nul

echo.
echo 已完成：
echo   - UDP %GAMEPORT% 入站放行
echo   - TCP %RCONPORT% 公网入站阻止（本机回环访问不受影响）
echo.
echo 如果服务器使用了其他端口，请把端口作为参数重新运行本脚本。
pause
