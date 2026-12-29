#!/usr/bin/env bash
# Download/update the official Windows Astroneer Dedicated Server (Steam app
# 728470) on a Linux host.  SteamCMD is told to fetch the Windows depot; the
# server itself is still run with Wine by the panel.
set -euo pipefail

INSTALL_DIR="${1:-${ASTRONEER_SERVER_DIR:-$HOME/AstroneerServer}}"
STEAMCMD="${STEAMCMD:-}"
if [ -z "$STEAMCMD" ]; then
    if command -v steamcmd >/dev/null 2>&1; then
        STEAMCMD="$(command -v steamcmd)"
    elif [ -x "$HOME/steamcmd/steamcmd.sh" ]; then
        STEAMCMD="$HOME/steamcmd/steamcmd.sh"
    else
        echo "未找到 steamcmd。请先安装 SteamCMD，例如 Ubuntu/Debian：" >&2
        echo "  sudo dpkg --add-architecture i386" >&2
        echo "  sudo apt update && sudo apt install -y steamcmd" >&2
        echo "也可以手动下载 SteamCMD 后用 STEAMCMD=/path/to/steamcmd.sh 运行本脚本。" >&2
        exit 1
    fi
fi

mkdir -p "$INSTALL_DIR"
echo "安装目录：$INSTALL_DIR"
echo "使用 SteamCMD：$STEAMCMD"
echo "正在下载 Windows 平台的 Astroneer Dedicated Server（app 728470）……"
"$STEAMCMD" \
    +@sSteamCmdForcePlatformType windows \
    +force_install_dir "$INSTALL_DIR" \
    +login anonymous \
    +app_update 728470 validate \
    +quit

if [ ! -f "$INSTALL_DIR/AstroServer.exe" ]; then
    echo "安装完成，但没有找到 $INSTALL_DIR/AstroServer.exe。" >&2
    echo "请确认 SteamCMD 输出没有错误；如果 app 728470 需要登录，请先手动下载服务器文件。" >&2
    exit 1
fi

cat <<EOF
服务器文件已安装到：$INSTALL_DIR
下一步：
  1. 准备 Wine 前缀：bash linux/prepare-wine.sh
  2. 把面板的服务器目录设置为：$INSTALL_DIR
  3. 在面板的“配置”页选择 IPv6 原生模式，保存公网 IPv4 后启动服务器。
EOF
