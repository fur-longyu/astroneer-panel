#!/usr/bin/env bash
# Create/update a 64-bit Wine prefix for the Windows Astroneer server.
# Wine 10.6+ is required for Astroneer's encrypted networking; older Wine can
# run the server only when encryption is disabled on the server and clients.
set -euo pipefail

WINE="${ASTRO_WINE:-}"
if [ -z "$WINE" ]; then
    if command -v wine64 >/dev/null 2>&1; then
        WINE="$(command -v wine64)"
    elif command -v wine >/dev/null 2>&1; then
        WINE="$(command -v wine)"
    else
        echo "未找到 Wine。请安装 Wine 10.6+（见 linux/README.md）。" >&2
        exit 1
    fi
fi

export WINEPREFIX="${WINEPREFIX:-$HOME/.wine-astroneer}"
export WINEARCH="${WINEARCH:-win64}"

echo "Wine：$WINE"
echo "前缀：$WINEPREFIX（$WINEARCH）"
"$WINE" wineboot -u
"$WINE" --version

cat <<EOF
Wine 前缀已就绪。
请在面板运行环境中使用同一个 WINEPREFIX，例如：
  export WINEPREFIX="$WINEPREFIX"
  export ASTRO_WINE="$WINE"
EOF
