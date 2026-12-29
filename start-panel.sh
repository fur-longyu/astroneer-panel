#!/usr/bin/env bash
# Start the Astroneer control panel on Linux/macOS.
# On a headless server use systemd (see linux/astroneer-panel.service) or run
# this script with explicit arguments, e.g.:
#   ./start-panel.sh --host 0.0.0.0 --port 8765
set -euo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
cd "$ROOT"

PY="${PYTHON:-python3}"
if ! command -v "$PY" >/dev/null 2>&1; then
    echo "未找到 Python 3：请安装 Python 3.10+ 或设置 PYTHON 环境变量。" >&2
    exit 1
fi
if ! "$PY" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)'; then
    echo "需要 Python 3.10 或更高版本。" >&2
    exit 1
fi

# Only try to open a desktop browser when a display is available.  Otherwise
# print the URL and let the user connect through an SSH tunnel.
if [ "$#" -eq 0 ] && { [ -n "${DISPLAY:-}" ] || [ -n "${WAYLAND_DISPLAY:-}" ]; }; then
    set -- --open
fi

exec "$PY" app.py "$@"
