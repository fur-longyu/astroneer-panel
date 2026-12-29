"""Entry point for ASTRO // CONTROL.

Usage:
    python app.py                 # local panel on http://127.0.0.1:8765
    python app.py --open          # ... and open the browser
    python app.py --host 0.0.0.0 --password "secret"
"""

from __future__ import annotations

import argparse
import os
import signal
import sys
import threading
import time
import webbrowser
from pathlib import Path

from astroneer_panel import APP_NAME, __version__
from astroneer_panel.web import PanelContext, PanelHandler, PanelHTTPServer


def _loopback(host: str) -> bool:
    return host in {"127.0.0.1", "localhost", "::1"}


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Astroneer Dedicated Server 可视化控制面板")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（默认仅本机 127.0.0.1）")
    parser.add_argument("--port", type=int, default=8765, help="监听端口（默认 8765）")
    parser.add_argument("--password", default=os.environ.get("ASTRO_PANEL_PASSWORD", ""),
                        help="远程访问密码（绑定非回环地址时必须设置）")
    parser.add_argument("--data-dir", default=str(Path(__file__).resolve().parent / "panel_data"),
                        help="面板状态与备份目录")
    parser.add_argument("--open", action="store_true", help="启动后打开浏览器")
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {__version__}")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if not _loopback(args.host) and not args.password:
        print("安全提示：绑定非本机地址时必须通过 --password 或 ASTRO_PANEL_PASSWORD 设置访问密码。", file=sys.stderr)
        return 2
    if not (1 <= args.port <= 65535):
        print("端口必须在 1-65535 之间。", file=sys.stderr)
        return 2

    project_dir = Path(__file__).resolve().parent
    data_dir = Path(args.data_dir).expanduser().resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    try:
        context = PanelContext(data_dir, project_dir, password=args.password)
    except Exception as exc:
        print(f"初始化失败：{exc}", file=sys.stderr)
        return 1

    context.store.state.setdefault("panel", {})
    context.store.state["panel"]["host"] = args.host
    context.store.state["panel"]["port"] = args.port
    try:
        context.store.save()
    except OSError:
        pass

    try:
        server = PanelHTTPServer((args.host, args.port), PanelHandler, context)
    except OSError as exc:
        print(f"无法监听 {args.host}:{args.port}：{exc}", file=sys.stderr)
        context.close()
        return 1

    display_host = "127.0.0.1" if args.host in {"0.0.0.0", "::"} else args.host
    if ":" in display_host and not display_host.startswith("["):
        display_host = f"[{display_host}]"
    url = f"http://{display_host}:{args.port}/"
    print("=" * 62)
    print(f"  {APP_NAME}  v{__version__}")
    print(f"  面板地址  {url}")
    print(f"  数据目录  {data_dir}")
    print(f"  服务器    {context.store.server_dir or '(尚未配置)'}")
    if context.store.save_folder:
        print(f"  存档目录  {context.store.save_folder}")
    if args.password:
        print("  访问密码  已启用")
    if not _loopback(args.host):
        print("  远程访问  已开启（请勿在公共网络中使用弱密码）")
    print("  关闭本窗口会优雅保存并停止由面板启动的服务器。")
    print("=" * 62)
    if args.open:
        def _open() -> None:
            time.sleep(0.6)
            try:
                webbrowser.open(url)
            except Exception:
                pass

        threading.Thread(target=_open, daemon=True).start()

    def _request_shutdown(signum, frame) -> None:  # noqa: ANN001
        print(f"\n收到信号 {signum}，正在停止面板及由面板启动的服务器……", flush=True)
        threading.Thread(target=server.shutdown, daemon=True).start()

    if hasattr(signal, "SIGTERM"):
        try:
            signal.signal(signal.SIGTERM, _request_shutdown)
        except (OSError, ValueError):
            pass

    try:
        server.serve_forever(poll_interval=0.4)
    except KeyboardInterrupt:
        print("\n正在退出……")
    finally:
        server.server_close()
        context.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
