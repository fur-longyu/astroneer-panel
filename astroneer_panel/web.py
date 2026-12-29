"""HTTP server and JSON API for the Astroneer control panel."""

from __future__ import annotations

import hmac
import json
import mimetypes
import os
import re
import secrets
import threading
import time
import traceback
import urllib.parse
import zipfile
from datetime import datetime, timedelta
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional

from . import APP_NAME, __version__
from .config_service import ConfigError, read_config, save_config
from .ini import backup_file
from .network import NetworkService, validate_domain
from .rcon import RconError, RconResult
from .server import ServerManager, utc_now_iso
from .state import (
    SERVER_EXE,
    StateStore,
    default_state,
    find_server,
    parse_run_script,
    settings_section,
)

CATEGORIES = ["Unlisted", "Blacklisted", "Whitelisted", "Admin", "Pending", "Owner"]


class ApiError(Exception):
    def __init__(self, message: str, status: int = 400, **extra: Any):
        super().__init__(message)
        self.message = message
        self.status = status
        self.extra = extra


class PanelContext:
    def __init__(self, data_dir: Path, project_dir: Path, password: str = ""):
        self.data_dir = Path(data_dir)
        self.project_dir = Path(project_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.store = StateStore(self.data_dir)
        self.events = self._event_log()
        self.manager = ServerManager(self.store, self.events)
        self.network = NetworkService(self.store, self.manager, self.project_dir)
        self.password = password or ""
        self.sessions: dict[str, float] = {}
        self.login_failures: dict[str, list[float]] = {}
        self.session_lock = threading.Lock()
        self.stop_ddns = threading.Event()
        self.ddns_thread = threading.Thread(
            target=self._ddns_loop, name="astro-ddns", daemon=True
        )
        self.ddns_thread.start()

    def _event_log(self):
        from .server import EventLog

        return EventLog()

    # ---------------------------------------------------------------- sessions
    @property
    def auth_required(self) -> bool:
        return bool(self.password)

    def create_session(self) -> str:
        token = secrets.token_urlsafe(32)
        with self.session_lock:
            self.sessions[token] = time.time() + 12 * 3600
        return token

    def valid_session(self, token: str) -> bool:
        if not token:
            return False
        with self.session_lock:
            expiry = self.sessions.get(token)
            if not expiry:
                return False
            if expiry < time.time():
                self.sessions.pop(token, None)
                return False
            return True

    def drop_session(self, token: str) -> None:
        with self.session_lock:
            self.sessions.pop(token, None)

    def login_allowed(self, address: str) -> bool:
        now = time.time()
        recent = [t for t in self.login_failures.get(address, []) if now - t < 300]
        self.login_failures[address] = recent
        return len(recent) < 8

    def login_failed(self, address: str) -> None:
        now = time.time()
        recent = [t for t in self.login_failures.get(address, []) if now - t < 300]
        recent.append(now)
        self.login_failures[address] = recent

    def login_succeeded(self, address: str) -> None:
        self.login_failures.pop(address, None)

    # ------------------------------------------------------------------- ddns
    def _ddns_loop(self) -> None:
        while not self.stop_ddns.wait(60):
            try:
                self.network.auto_sync_if_due()
            except Exception:
                continue

    def close(self) -> None:
        self.stop_ddns.set()
        try:
            self.manager.shutdown()
        except Exception:
            pass


class PanelHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], handler, context: PanelContext):
        self.context = context
        super().__init__(address, handler)


def _bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _save_name(value: Any) -> str:
    name = str(value or "").strip()
    if not name:
        raise ApiError("存档名称不能为空")
    if len(name) > 200 or any(ch in name for ch in '\r\n"/\\'):
        raise ApiError("存档名称不合法")
    if name in {".", ".."}:
        raise ApiError("存档名称不合法")
    return name


def _quote_arg(value: str) -> str:
    return '"' + value.replace('"', "") + '"'


def _rcon_data(result: RconResult) -> Any:
    return result.data


def _require_rcon_success(result: RconResult, label: str) -> None:
    if isinstance(result.data, dict) and result.data.get("status") is False:
        raise ApiError(f"{label}失败：{result.data.get('_message') or result.raw or '未知错误'}")
    text = (result.raw or "").lower()
    if ("status\": false" in text) or ("error" in text and "status" not in text and not text.startswith("{")):
        raise ApiError(f"{label}失败：{result.raw}")


def build_status(ctx: PanelContext) -> dict[str, Any]:
    store = ctx.store
    manager = ctx.manager
    status = manager.status()
    config = read_config(store, manager)
    state = store.state
    files = manager.save_files()
    runtime = manager.runtime_info()
    rcon_cfg = manager.rcon_config()
    domain = str(state.get("public_domain") or "").strip()
    mode = state.get("connection_mode") or "direct"
    game_port = config["engine"].get("port") or 7777
    public_ip = manager.public_ip_setting()
    public_ipv4 = str(state.get("public_ipv4") or "").strip()
    if not public_ipv4:
        try:
            public_ipv4 = ctx.network.external_ipv4() or ""
        except Exception:
            public_ipv4 = ""
    astro_ini = manager.read_astro_settings()
    active_save = ""
    max_players = 8
    if astro_ini is not None:
        section = settings_section(astro_ini)
        active_save = astro_ini.get(section, "ActiveSaveFileDescriptiveName", "") or ""
        raw_max = astro_ini.get(section, "MaximumPlayerCount", "")
        try:
            if raw_max:
                max_players = int(float(raw_max))
        except (TypeError, ValueError):
            max_players = 8
    expected_public = "127.0.0.1" if mode == "bridge" else public_ipv4
    client_exe = ctx.network.client_exe_path().is_file()
    server_ok = bool(store.server_dir and (store.server_dir / SERVER_EXE).is_file())
    ipv6_ok = bool(config["engine"].get("ipv6_enabled"))
    rcon_ok = bool(rcon_cfg["enabled"] and rcon_cfg["password"])
    save_ok = bool(files)
    domain_ok = bool(domain) or mode != "bridge"
    public_ok = public_ip == expected_public and bool(expected_public)
    bridge_ok = bool(client_exe) or mode != "bridge"

    onboarding = [
        {
            "id": "server",
            "label": "找到服务器文件",
            "ok": server_ok,
            "hint": str(store.server_dir) if server_ok else "请在配置页指定 ASTRONEER Dedicated Server 目录",
            "page": "config",
        },
        {
            "id": "save",
            "label": "服务器存档",
            "ok": True,
            "hint": (
                f"已发现 {len(files)} 个存档"
                if save_ok
                else "暂无存档，服务器仍可启动；首次进服后在 Server Admin 中新建游戏"
            ),
            "page": "saves",
        },
        {
            "id": "rcon",
            "label": "启用 RCON 远程管理",
            "ok": rcon_ok,
            "hint": "ConsolePort 与 ConsolePassword 已设置" if rcon_ok else "在配置页启用 RCON，建议使用强密码",
            "page": "config",
        },
        {
            "id": "ipv6",
            "label": "服务器启用 IPv6",
            "ok": ipv6_ok,
            "hint": "Engine.ini: net.DisableIPv6=0" if ipv6_ok else "在配置页打开 IPv6 网络开关",
            "page": "config",
        },
        {
            "id": "domain",
            "label": "配置 IPv6 域名（可选）",
            "ok": domain_ok,
            "hint": (
                domain
                if domain
                else "原生 IPv6 不依赖域名；填写后可检查 AAAA 并使用 DDNS"
            ),
            "page": "network",
        },
        {
            "id": "public_ip",
            "label": "PublicIP 为服务器公网 IPv4",
            "ok": public_ok,
            "hint": f"当前 {public_ip or '(空)'}，应为 {expected_public or '(尚无法获取公网 IPv4)'}",
            "page": "network",
        },
    ]
    if mode == "bridge":
        onboarding.append(
            {
                "id": "bridge",
                "label": "生成 AstroBridge 联机包",
                "ok": bridge_ok,
                "hint": "客户端已构建，可在联机页打包" if bridge_ok else "缺少 dist/AstroBridge.exe",
                "page": "network",
            }
        )

    warnings: list[str] = []
    if not server_ok:
        warnings.append("还没有配置有效的服务器目录。")
    if server_ok and not save_ok:
        warnings.append("目前没有存档；服务器可以启动，首次进服后由房主在 Server Admin 中新建游戏。")
    if server_ok and runtime.get("backend") == "wine" and not runtime.get("wine_available"):
        warnings.append(
            "未找到 Wine。Linux 下需要用 Wine 10.6+ 运行官方 Windows 专用服务器；"
            "安装后重启面板，或设置 ASTRO_WINE。"
        )
    if server_ok and not rcon_ok:
        warnings.append("RCON 尚未启用：无法查看玩家、保存与执行远程命令。")
    if server_ok and not ipv6_ok:
        warnings.append("Engine.ini 未启用 IPv6；服务器将只提供 IPv4 连接。")
    if not expected_public:
        warnings.append("还没有服务器公网 IPv4；请在联机页填写 PublicIP。")
    elif public_ip != expected_public:
        warnings.append("PublicIP 与联机设置不匹配，修改后需要重启服务器才能生效。")
    if mode == "bridge" and not client_exe:
        warnings.append("尚未构建 AstroBridge.exe。")


    join_address = (
        f"127.0.0.1:{game_port}"
        if mode == "bridge"
        else (f"{public_ipv4}:{game_port}" if public_ipv4 else "")
    )
    return {
        "ok": True,
        "time": utc_now_iso(),
        "panel": {
            "name": APP_NAME,
            "version": __version__,
            "host": ctx.store.state.get("panel", {}).get("host", "127.0.0.1"),
            "port": ctx.store.state.get("panel", {}).get("port", 8765),
            "auth_required": ctx.auth_required,
            "platform": "windows" if os.name == "nt" else "linux",
        },
        "server": status,
        "config": {
            "server_dir": str(store.server_dir) if store.server_dir else "",
            "server_dir_exists": server_ok,
            "save_folder": str(store.save_folder) if store.save_folder else "",
            "save_folder_exists": bool(store.save_folder and store.save_folder.exists()),
            "server_name": store.state.get("server_name") or "",
            "public_domain": domain,
            "public_ipv4": public_ipv4,
            "connection_mode": mode,
            "platform": "windows" if os.name == "nt" else "linux",
            "game_port": game_port,
            "ipv6_enabled": ipv6_ok,
            "rcon_enabled": bool(rcon_cfg["enabled"]),
            "rcon_password_set": bool(rcon_cfg["password"]),
            "rcon_port": rcon_cfg["port"] or None,
            "public_ip": public_ip,
            "expected_public_ip": expected_public,
            "join_address": join_address,
            "active_save": active_save,
            "max_players": max_players,
            "saves_count": len(files),
            "client_exe": client_exe,
            "client_ipv6_enabled": ctx.network.client_ipv6_enabled(),
        },
        "onboarding": onboarding,
        "warnings": warnings,
        "runtime": runtime,
        "token_required": ctx.auth_required,
    }


def _player_list(status: dict[str, Any]) -> list[dict[str, Any]]:
    players = ((status.get("rcon") or {}).get("players") or []) if status else []
    return players if isinstance(players, list) else []


def _disk_saves(manager: ServerManager) -> list[dict[str, Any]]:
    return manager.save_files()


def list_saves(ctx: PanelContext) -> dict[str, Any]:
    manager = ctx.manager
    status = manager.status()
    active = ""
    rcon_error: Optional[str] = None
    rcon_saves: list[dict[str, Any]] = []
    if status["running"] and status["rcon"]["available"]:
        try:
            result = manager.send_rcon("ListGames", timeout=3.0)
            data = result.data if isinstance(result.data, dict) else {}
            active = str(data.get("activeSaveName") or "")
            for entry in data.get("gameList") or []:
                if isinstance(entry, dict):
                    rcon_saves.append(
                        {
                            "name": str(entry.get("name") or ""),
                            "date": str(entry.get("date") or ""),
                            "creative": bool(entry.get("bHasBeenFlaggedAsCreativeModeSave")),
                        }
                    )
        except (RuntimeError, RconError) as exc:
            rcon_error = str(exc)
    if not active:
        ini = manager.read_astro_settings()
        if ini:
            active = ini.get(settings_section(ini), "ActiveSaveFileDescriptiveName", "") or ""
    files = manager.save_files()
    for item in files:
        item["active"] = item["name"] == active
    backups = _list_backups(ctx)
    return {
        "ok": True,
        "running": status["running"],
        "active": active,
        "rcon": {"available": status["rcon"]["available"], "error": rcon_error, "saves": rcon_saves},
        "disk": {
            "folders": [
                {
                    "id": folder,
                    "path": str(path),
                    "exists": path.exists(),
                    "save_files": len([f for f in files if f["folder"] == folder]),
                }
                for folder, path in manager.save_dirs()
            ],
            "files": files,
        },
        "backups": backups,
    }


def _backs_dir(ctx: PanelContext) -> Path:
    path = ctx.data_dir / "saves-backups"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _list_backups(ctx: PanelContext) -> list[dict[str, Any]]:
    result = []
    directory = ctx.data_dir / "saves-backups"
    if not directory.exists():
        return result
    for path in sorted(directory.glob("*.zip"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            stat = path.stat()
            result.append(
                {
                    "name": path.name,
                    "size": stat.st_size,
                    "mtime": datetime.fromtimestamp(stat.st_mtime)
                    .astimezone()
                    .isoformat(timespec="seconds"),
                }
            )
        except OSError:
            continue
    return result


def create_save_backup(ctx: PanelContext) -> dict[str, Any]:
    files = _disk_saves(ctx.manager)
    target_dir = _backs_dir(ctx)
    name = "saves-" + time.strftime("%Y%m%d-%H%M%S") + ".zip"
    target = target_dir / name
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for item in files:
            for folder, directory in ctx.manager.save_dirs():
                if folder == item["folder"]:
                    source = directory / item["filename"]
                    if source.is_file():
                        zf.write(source, arcname=f"{folder}/{source.name}")
                    break
        zf.writestr(
            "manifest.json",
            json.dumps(
                {
                    "created": utc_now_iso(),
                    "active": ctx.store.state.get("server_name"),
                    "files": [f["filename"] for f in files],
                },
                ensure_ascii=False,
                indent=2,
            ),
        )
    ctx.events.add("panel", f"已创建存档备份 {name}（{len(files)} 个文件）", "success")
    return {"ok": True, "name": name, "files": len(files), "size": target.stat().st_size}


def network_snapshot(ctx: PanelContext, force: bool = False) -> dict[str, Any]:
    data = ctx.network.snapshot(force=force)
    data["panel_url"] = ctx.store.state.get("client_config_path", "")
    return data


def save_download_path(ctx: PanelContext, folder: str, filename: str) -> Path:
    directory = dict(ctx.manager.save_dirs()).get(folder)
    if directory is None:
        raise ApiError("存档目录不存在", 404)
    safe = Path(filename).name
    if safe != filename or not safe.lower().endswith(".savegame"):
        raise ApiError("文件名不合法")
    path = directory / safe
    if not path.is_file():
        raise ApiError("存档不存在", 404)
    return path


class PanelHandler(BaseHTTPRequestHandler):
    server_version = "AstroPanel/" + __version__
    protocol_version = "HTTP/1.1"

    @property
    def ctx(self) -> PanelContext:
        return self.server.context  # type: ignore[attr-defined]

    # -------------------------------------------------------------- plumbing
    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
        # API requests can be noisy; keep them out of the interactive console,
        # but errors are always printed with extra context.
        try:
            if args and str(args[0]).startswith("static"):
                return
            if args and " 500 " in " ".join(str(a) for a in args):
                super().log_message(fmt, *args)
        except Exception:
            pass

    def _cookie_token(self) -> str:
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except Exception:
            return ""
        morsel = cookie.get("astro_session")
        return morsel.value if morsel else ""

    def _authenticated(self) -> bool:
        if not self.ctx.auth_required:
            return True
        return self.ctx.valid_session(self._cookie_token())

    def _security_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
            "script-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'",
        )

    def _send_json(self, data: Any, status: int = 200, headers: Optional[dict[str, str]] = None) -> None:
        body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self._security_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if headers:
            for key, value in headers.items():
                self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _send_bytes(
        self,
        body: bytes,
        status: int = 200,
        content_type: str = "application/octet-stream",
        headers: Optional[dict[str, str]] = None,
    ) -> None:
        self.send_response(status)
        self._security_headers()
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if headers:
            for key, value in headers.items():
                self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _send_file(
        self,
        path: Path,
        content_type: Optional[str] = None,
        download_name: Optional[str] = None,
    ) -> None:
        if not path.is_file():
            raise ApiError("文件不存在", 404)
        stat = path.stat()
        self.send_response(200)
        self._security_headers()
        self.send_header("Content-Type", content_type or "application/octet-stream")
        self.send_header("Content-Length", str(stat.st_size))
        self.send_header("Cache-Control", "no-store")
        if download_name:
            self.send_header("Content-Disposition", _content_disposition(download_name))
        self.end_headers()
        if self.command == "HEAD":
            return
        with path.open("rb") as handle:
            while True:
                chunk = handle.read(1024 * 256)
                if not chunk:
                    break
                self.wfile.write(chunk)

    def _read_body(self, limit: int = 2 * 1024 * 1024) -> bytes:
        length_header = self.headers.get("Content-Length", "")
        try:
            length = int(length_header or "0")
        except ValueError as exc:
            raise ApiError("Content-Length 不合法") from exc
        if length < 0 or length > limit:
            raise ApiError("请求内容过大", 413)
        if length == 0:
            return b""
        return self.rfile.read(length)

    def _read_json(self) -> dict[str, Any]:
        body = self._read_body()
        if not body:
            return {}
        try:
            data = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ApiError("JSON 请求体不合法") from exc
        if not isinstance(data, dict):
            raise ApiError("JSON 请求体必须是对象")
        return data

    # ---------------------------------------------------------------- methods
    def do_GET(self) -> None:  # noqa: N802
        self._handle("GET")

    def do_HEAD(self) -> None:  # noqa: N802
        self._handle("HEAD")

    def do_POST(self) -> None:  # noqa: N802
        self._handle("POST")

    def do_DELETE(self) -> None:  # noqa: N802
        self._handle("DELETE")

    def _handle(self, method: str) -> None:
        try:
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
            if method in {"GET", "HEAD"} and not path.startswith("/api/"):
                return self._serve_static(path)
            if path == "/api/login" and method == "POST":
                return self._login()
            if path == "/api/session" and method == "GET":
                return self._session()
            if path == "/api/logout" and method == "POST":
                return self._logout()
            if not self._authenticated():
                if self.ctx.auth_required:
                    raise ApiError("未登录", 401, auth_required=True)
            self._dispatch(method, path, query)
        except ApiError as exc:
            payload = {"ok": False, "error": exc.message, **exc.extra}
            try:
                self._send_json(payload, exc.status)
            except Exception:
                pass
        except ConfigError as exc:
            try:
                self._send_json({"ok": False, "error": str(exc)}, 400)
            except Exception:
                pass
        except RconError as exc:
            try:
                self._send_json({"ok": False, "error": str(exc)}, 400)
            except Exception:
                pass
        except (ValueError, RuntimeError) as exc:
            try:
                self._send_json({"ok": False, "error": str(exc)}, 400)
            except Exception:
                pass
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:  # pragma: no cover - defensive HTTP guard
            traceback.print_exc()
            try:
                self._send_json(
                    {"ok": False, "error": f"服务器内部错误：{exc}"}, 500
                )
            except Exception:
                pass

    # ---------------------------------------------------------------- session
    def _session(self) -> None:
        self._send_json(
            {
                "ok": True,
                "auth_required": self.ctx.auth_required,
                "authenticated": self._authenticated(),
                "panel": {"name": APP_NAME, "version": __version__},
            }
        )

    def _login(self) -> None:
        data = self._read_json()
        if not self.ctx.auth_required:
            return self._send_json({"ok": True, "authenticated": True})
        address = self.client_address[0] if self.client_address else "?"
        if not self.ctx.login_allowed(address):
            raise ApiError("登录失败次数过多，请 5 分钟后再试", 429)
        password = str(data.get("password") or "")
        if not hmac.compare_digest(password, self.ctx.password):
            self.ctx.login_failed(address)
            raise ApiError("访问密码不正确", 401)
        token = self.ctx.create_session()
        self.ctx.login_succeeded(address)
        cookie = (
            f"astro_session={token}; Path=/; HttpOnly; SameSite=Strict; "
            f"Max-Age={12 * 3600}"
        )
        self._send_json(
            {"ok": True, "authenticated": True},
            headers={"Set-Cookie": cookie},
        )

    def _logout(self) -> None:
        self.ctx.drop_session(self._cookie_token())
        self._send_json(
            {"ok": True},
            headers={"Set-Cookie": "astro_session=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"},
        )

    # --------------------------------------------------------------- dispatch
    def _dispatch(self, method: str, path: str, query: dict[str, list[str]]) -> None:
        if method in {"GET", "HEAD"}:
            if path == "/api/status":
                return self._send_json(build_status(self.ctx))
            if path == "/api/config":
                return self._send_json({"ok": True, **read_config(self.ctx.store, self.ctx.manager)})
            if path == "/api/config/detect":
                return self._detect_config()
            if path == "/api/saves":
                return self._send_json(list_saves(self.ctx))
            if path == "/api/network":
                force = _bool(_first(query, "refresh"))
                return self._send_json({"ok": True, **network_snapshot(self.ctx, force=force)})
            if path == "/api/logs":
                since = _int(_first(query, "since"), 0)
                limit = min(4000, max(1, _int(_first(query, "limit"), 500)))
                entries, next_id = self.ctx.events.since(since, limit)
                return self._send_json({"ok": True, "entries": entries, "next": next_id})
            if path == "/api/backups":
                return self._send_json({"ok": True, "backups": _list_backups(self.ctx)})
            return self._get_download(path, query)

        if method == "POST":
            if path == "/api/server/start":
                return self._send_json({"ok": True, "server": self.ctx.manager.start()})
            if path == "/api/server/stop":
                data = self._read_json()
                return self._send_json(
                    {
                        "ok": True,
                        "server": self.ctx.manager.stop(
                            save=_bool(data.get("save"), True), force=_bool(data.get("force"), False)
                        ),
                    }
                )
            if path == "/api/server/restart":
                data = self._read_json()
                return self._send_json(
                    {
                        "ok": True,
                        "server": self.ctx.manager.restart(
                            save=_bool(data.get("save"), True), force=_bool(data.get("force"), False)
                        ),
                    }
                )
            if path == "/api/server/save":
                result = self.ctx.manager.save_now()
                return self._send_json({"ok": True, "result": result.as_dict()})
            if path == "/api/config":
                payload = self._read_json()
                result = save_config(self.ctx.store, self.ctx.manager, payload)
                self.ctx.network.invalidate()
                self.ctx.events.add("panel", "配置文件已保存", "success")
                return self._send_json(result)
            if path == "/api/rcon/test":
                self.ctx.manager.force_refresh()
                return self._send_json({"ok": True, "server": self.ctx.manager.status()})
            if path == "/api/rcon/command":
                data = self._read_json()
                command = str(data.get("command") or "").strip()
                if not command:
                    raise ApiError("命令不能为空")
                if len(command) > 2000:
                    raise ApiError("命令过长")
                result = self.ctx.manager.send_rcon(command, timeout=5.0)
                return self._send_json({"ok": True, "result": result.as_dict()})
            if path == "/api/players/kick":
                return self._kick_player()
            if path == "/api/players/category":
                return self._player_category()
            if path == "/api/players/whitelist":
                return self._whitelist()
            if path == "/api/saves/upload":
                return self._upload_save(query)
            if path == "/api/saves/load":
                return self._load_save()
            if path == "/api/saves/backup":
                return self._send_json(create_save_backup(self.ctx))
            if path == "/api/network/connection":
                data = self._read_json()
                result = self.ctx.network.update_connection(
                    str(data.get("mode") or "direct"),
                    str(data.get("domain") or ""),
                    write_config=_bool(data.get("write_config"), True),
                    public_ipv4=str(data.get("public_ipv4") or ""),
                )
                self.ctx.events.add("panel", "联机连接设置已更新", "success")
                return self._send_json({"ok": True, **result})
            if path == "/api/network/ddns":
                data = self._read_json()
                result = self.ctx.network.save_ddns(data)
                self.ctx.events.add("panel", "DDNS 设置已保存", "success")
                return self._send_json({"ok": True, **result})
            if path == "/api/network/ddns/sync":
                record = self.ctx.network.sync_ddns()
                return self._send_json({"ok": True, "result": record})
            if path == "/api/network/client-ipv6":
                result = self.ctx.network.enable_client_ipv6()
                return self._send_json({"ok": True, "result": result})
            if path == "/api/client/package":
                target = self.ctx.network.build_client_package()
                return self._send_json({"ok": True, "name": target.name, "size": target.stat().st_size})

        if method == "DELETE":
            if path == "/api/backups":
                name = _first(query, "name")
                if not name:
                    raise ApiError("缺少备份文件名")
                safe = Path(name).name
                if safe != name or not safe.endswith(".zip"):
                    raise ApiError("备份文件名不合法")
                target = _backs_dir(self.ctx) / safe
                if not target.is_file():
                    raise ApiError("备份不存在", 404)
                target.unlink()
                return self._send_json({"ok": True})

        raise ApiError("接口不存在", 404)

    def _detect_config(self) -> None:
        server = find_server()
        if server is None:
            raise ApiError("没有自动找到 Astroneer Dedicated Server，请手动填写服务器目录。", 404)
        parsed = parse_run_script(server)
        suggestion = default_state(server)
        return self._send_json(
            {
                "ok": True,
                "server_dir": str(server),
                "save_folder": suggestion.get("save_folder") or parsed.get("save_folder") or "",
                "server_name": suggestion.get("server_name") or parsed.get("server_name") or server.name,
                "public_domain": suggestion.get("public_domain") or "",
            }
        )

    # ---------------------------------------------------------------- players
    def _kick_player(self) -> None:
        data = self._read_json()
        guid = str(data.get("guid") or "").strip()
        if not guid or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", guid):
            raise ApiError("玩家 GUID 不合法")
        result = self.ctx.manager.send_rcon("KickPlayerGuid " + guid, timeout=3.0)
        self.ctx.events.add("panel", f"已请求踢出玩家 {guid}", "info")
        time.sleep(0.5)
        self.ctx.manager.force_refresh()
        return self._send_json({"ok": True, "result": result.as_dict()})

    def _player_category(self) -> None:
        data = self._read_json()
        name = str(data.get("name") or "").strip()
        category = str(data.get("category") or "").strip()
        if not name:
            raise ApiError("该玩家还没有可用的 Steam 名称，无法修改权限")
        if category not in CATEGORIES:
            raise ApiError("权限类别不合法")
        if category == "Owner":
            raise ApiError("不能把玩家设置为 Owner")
        result = self.ctx.manager.send_rcon(
            f"SetPlayerCategoryForPlayerName {_quote_arg(name)} {category}", timeout=3.0
        )
        _require_rcon_success(result, "修改玩家权限")
        self.ctx.events.add("panel", f"已将 {name} 的权限设为 {category}", "success")
        time.sleep(0.5)
        self.ctx.manager.force_refresh()
        return self._send_json({"ok": True, "result": result.as_dict()})

    def _whitelist(self) -> None:
        data = self._read_json()
        enabled = _bool(data.get("enabled"), False)
        result = self.ctx.manager.send_rcon(
            "SetDenyUnlisted " + ("true" if enabled else "false"), timeout=3.0
        )
        self.ctx.events.add(
            "panel", "白名单已" + ("启用" if enabled else "关闭"), "success"
        )
        time.sleep(0.5)
        self.ctx.manager.force_refresh()
        return self._send_json({"ok": True, "result": result.as_dict()})

    # ------------------------------------------------------------------ saves
    def _upload_save(self, query: dict[str, list[str]]) -> None:
        filename = _first(query, "filename") or ""
        safe = Path(filename).name
        if safe != filename or not safe.lower().endswith(".savegame"):
            raise ApiError("只能上传 .savegame 文件")
        folder = _first(query, "folder") or "primary"
        directories = dict(self.ctx.manager.save_dirs())
        if folder not in directories:
            raise ApiError("存档目录不存在", 404)
        directory = directories[folder]
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / safe
        overwrite = _bool(_first(query, "overwrite"), False)
        if target.exists() and not overwrite:
            raise ApiError("同名存档已存在，请选择覆盖或先改名", 409)
        length_header = self.headers.get("Content-Length", "")
        try:
            length = int(length_header or "0")
        except ValueError as exc:
            raise ApiError("Content-Length 不合法") from exc
        if length <= 0:
            raise ApiError("上传内容为空")
        if length > 1024 * 1024 * 1024:
            raise ApiError("存档超过 1GB 限制", 413)
        tmp = target.with_name(target.name + ".uploading")
        remaining = length
        with tmp.open("wb") as handle:
            while remaining > 0:
                chunk = self.rfile.read(min(1024 * 256, remaining))
                if not chunk:
                    break
                handle.write(chunk)
                remaining -= len(chunk)
        if remaining != 0:
            tmp.unlink(missing_ok=True)
            raise ApiError("上传中断", 400)
        os.replace(tmp, target)
        self.ctx.events.add("panel", f"已上传存档 {safe}（{length} 字节）", "success")
        return self._send_json({"ok": True, "filename": safe, "size": length})

    def _load_save(self) -> None:
        data = self._read_json()
        name = _save_name(data.get("name"))
        manager = self.ctx.manager
        if manager.is_running():
            if not manager.rcon_config()["enabled"]:
                raise ApiError("服务器正在运行，但 RCON 未启用，无法切换存档")
            result = manager.send_rcon("LoadGame " + _quote_arg(name), timeout=4.0)
            _require_rcon_success(result, "切换存档")
            time.sleep(1.5)
            manager.force_refresh()
            self.ctx.events.add("panel", f"已请求切换到存档 {name}", "success")
            return self._send_json(
                {"ok": True, "message": f"已请求加载存档 {name}", "result": result.as_dict()}
            )
        ini = manager.read_astro_settings()
        if ini is None:
            raise ApiError("找不到服务器配置文件")
        ini.set(settings_section(ini), "ActiveSaveFileDescriptiveName", name)
        ini.save(backup_dir=self.ctx.store.backup_dir)
        self.ctx.events.add("panel", f"已把活动存档设为 {name}（下次启动生效）", "success")
        return self._send_json(
            {"ok": True, "message": f"已设为启动存档 {name}（服务器未运行，将在下次启动时生效）"}
        )

    def _get_download(self, path: str, query: dict[str, list[str]]) -> None:
        if path == "/api/saves/download":
            folder = _first(query, "folder") or "primary"
            filename = _first(query, "filename") or ""
            target = save_download_path(self.ctx, folder, filename)
            return self._send_file(target, download_name=target.name)
        if path == "/api/backups/download":
            name = Path(_first(query, "name") or "").name
            target = _backs_dir(self.ctx) / name
            if not name.endswith(".zip") or not target.is_file():
                raise ApiError("备份不存在", 404)
            return self._send_file(target, download_name=name)
        if path == "/api/client/download":
            exe = self.ctx.network.client_exe_path()
            if not exe.is_file():
                raise ApiError("AstroBridge 客户端尚未构建", 404)
            return self._send_file(exe, download_name="AstroBridge.exe")
        if path == "/api/client/package":
            target = self.ctx.network.build_client_package()
            return self._send_file(target, download_name=target.name)
        raise ApiError("接口不存在", 404)

    # ---------------------------------------------------------------- static
    def _serve_static(self, path: str) -> None:
        if path in {"/", "/index.html"}:
            target = self.ctx.project_dir / "static" / "index.html"
            return self._send_file(target, "text/html; charset=utf-8")
        if path == "/favicon.ico":
            target = self.ctx.project_dir / "static" / "favicon.svg"
            if target.is_file():
                return self._send_file(target, "image/svg+xml")
            return self._send_bytes(b"", 204, "image/x-icon")
        if path.startswith("/static/"):
            base = self.ctx.project_dir / "static"
            relative = urllib.parse.unquote(path[len("/static/") :])
            target = (base / relative).resolve()
            try:
                target.relative_to(base.resolve())
            except ValueError as exc:
                raise ApiError("文件不存在", 404) from exc
            if not target.is_file():
                raise ApiError("文件不存在", 404)
            mime = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
            if target.suffix == ".js":
                mime = "text/javascript; charset=utf-8"
            elif target.suffix == ".css":
                mime = "text/css; charset=utf-8"
            return self._send_file(target, mime)
        if path.startswith("/tools/"):
            base = self.ctx.project_dir / "tools"
            relative = urllib.parse.unquote(path[len("/tools/") :])
            target = (base / relative).resolve()
            try:
                target.relative_to(base.resolve())
            except ValueError as exc:
                raise ApiError("文件不存在", 404) from exc
            if not target.is_file():
                raise ApiError("文件不存在", 404)
            return self._send_file(target, download_name=target.name)
        raise ApiError("页面不存在", 404)


def _content_disposition(filename: str) -> str:
    fallback = re.sub(r"[^\x20-\x7e]", "_", filename).replace('"', "")
    quoted = urllib.parse.quote(filename)
    return f'attachment; filename="{fallback}"; filename*=UTF-8\'\'{quoted}'


def _first(query: dict[str, list[str]], key: str) -> Optional[str]:
    values = query.get(key)
    if not values:
        return None
    return values[0]


def _int(value: Optional[str], default: int) -> int:
    try:
        return int(value) if value is not None else default
    except (TypeError, ValueError):
        return default
