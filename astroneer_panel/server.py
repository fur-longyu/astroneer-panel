"""Server lifecycle and the polling RCON monitor."""

from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .ini import IniFile
from .netinfo import is_public_ipv4
from .procs import find_server_processes
from .rcon import RconError, RconResult, RconSession
from .state import (
    DEFAULT_GAME_PORT,
    ENGINE_REL,
    SERVER_EXE,
    SETTINGS_REL,
    StateStore,
    settings_section,
)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _as_int(value: Any, default: Optional[int] = None) -> Optional[int]:
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return default


def find_wine() -> Optional[str]:
    """Locate a Wine executable for hosting the official server on Linux."""
    override = (os.environ.get("ASTRO_WINE") or "").strip()
    if override:
        found = shutil.which(override)
        if found:
            return found
        candidate = Path(override).expanduser()
        if candidate.is_file():
            return str(candidate)
        return None
    for name in ("wine64", "wine"):
        found = shutil.which(name)
        if found:
            return found
    return None


@dataclass
class LogEntry:
    id: int
    time: str
    source: str
    level: str
    message: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "time": self.time,
            "source": self.source,
            "level": self.level,
            "message": self.message,
        }


class EventLog:
    def __init__(self, maxlen: int = 4000):
        self._entries: deque[LogEntry] = deque(maxlen=maxlen)
        self._lock = threading.Lock()
        self._next_id = 1

    def add(self, source: str, message: str, level: str = "info") -> int:
        message = str(message).rstrip("\r\n")
        if len(message) > 12000:
            message = message[:12000] + "…"
        with self._lock:
            entry = LogEntry(self._next_id, utc_now_iso(), source, level, message)
            self._next_id += 1
            self._entries.append(entry)
        return entry.id

    def since(self, after_id: int = 0, limit: int = 2000) -> tuple[list[dict[str, Any]], int]:
        with self._lock:
            entries = [e.as_dict() for e in self._entries if e.id > after_id]
            next_id = self._next_id - 1
        if len(entries) > limit:
            entries = entries[-limit:]
        return entries, next_id


class ServerManager:
    """Owns the Astroneer process and periodically polls its RCON socket."""

    POLL_INTERVAL = 3.0
    MONITOR_GRACE = 1.2

    def __init__(self, store: StateStore, events: EventLog, rcon_host: str = "127.0.0.1"):
        self.store = store
        self.events = events
        self.rcon_host = rcon_host
        self._op_lock = threading.RLock()
        self._lock = threading.RLock()
        self._rcon_lock = threading.Lock()
        self._proc: Optional[subprocess.Popen[bytes]] = None
        self._stdin_handle = None
        self._started_at: Optional[float] = None
        self._last_exit: Optional[dict[str, Any]] = None
        self._phase = "stopped"
        self._rcon_available = False
        self._rcon_error: Optional[str] = None
        self._rcon_session: Optional[RconSession] = None
        self._rcon_sig: Optional[tuple[int, str]] = None
        self._rcon_stats: Optional[dict[str, Any]] = None
        self._rcon_players: list[dict[str, Any]] = []
        self._rcon_updated_at: Optional[str] = None
        self._initializing = False
        self._last_logged_rcon_error: Optional[str] = None
        self._stop_monitor = threading.Event()
        self._monitor = threading.Thread(
            target=self._monitor_loop, name="astro-rcon-monitor", daemon=True
        )
        self._monitor.start()

    # ---------------------------------------------------------------- config
    def _paths(self) -> dict[str, Optional[Path]]:
        return self.store.server_paths()

    def read_astro_settings(self) -> Optional[IniFile]:
        path = self._paths()["settings"]
        if path is None:
            return None
        ini = IniFile(path)
        return ini if ini.path and ini.path.exists() else None

    def read_engine(self) -> Optional[IniFile]:
        path = self._paths()["engine"]
        if path is None:
            return None
        ini = IniFile(path)
        return ini if ini.path and ini.path.exists() else None

    def rcon_config(self) -> dict[str, Any]:
        ini = self.read_astro_settings()
        section = settings_section(ini) if ini else ""
        port = _as_int(ini.get(section, "ConsolePort", ""), 0) if ini else 0
        password = (ini.get(section, "ConsolePassword", "") or "") if ini else ""
        return {
            "port": port or 0,
            "password": password,
            "enabled": bool(port and 1 <= port <= 65535),
        }

    def _close_rcon_session(self) -> None:
        session = self._rcon_session
        self._rcon_session = None
        self._rcon_sig = None
        if session is not None:
            try:
                session.close()
            except Exception:
                pass

    def _ensure_rcon_session(self, cfg: Optional[dict[str, Any]] = None) -> Optional[RconSession]:
        cfg = cfg or self.rcon_config()
        if not cfg.get("enabled"):
            self._close_rcon_session()
            return None
        signature = (int(cfg["port"]), str(cfg.get("password") or ""))
        if self._rcon_session is None or self._rcon_sig != signature:
            self._close_rcon_session()
            self._rcon_session = RconSession(
                self.rcon_host, signature[0], signature[1], timeout=3.0
            )
            self._rcon_sig = signature
        return self._rcon_session

    def game_port(self) -> int:
        engine = self.read_engine()
        if engine is None:
            return DEFAULT_GAME_PORT
        port = _as_int(engine.get("URL", "Port", ""), None)
        return port if port and 1 <= port <= 65535 else DEFAULT_GAME_PORT

    def ipv6_enabled(self) -> bool:
        engine = self.read_engine()
        if engine is None:
            return False
        value = engine.get("SystemSettings", "net.DisableIPv6", "")
        return str(value).strip().lower() in {"0", "false", "no", "off"}

    def public_ip_setting(self) -> str:
        ini = self.read_astro_settings()
        if ini is None:
            return ""
        return ini.get(settings_section(ini), "PublicIP", "") or ""

    def server_name_setting(self) -> str:
        ini = self.read_astro_settings()
        name = ini.get(settings_section(ini), "ServerName", "") if ini else ""
        name = (name or "").strip()
        return name or self.store.state.get("server_name") or "Astroneer"

    def runtime_info(self) -> dict[str, Any]:
        """Describe how this host will launch the Windows dedicated server."""
        if os.name == "nt":
            return {"backend": "windows", "wine_available": True, "wine_path": None}
        wine = find_wine()
        return {
            "backend": "wine",
            "wine_available": bool(wine),
            "wine_path": wine,
            "wine_prefix": os.environ.get("ASTRO_WINE_PREFIX")
            or os.environ.get("WINEPREFIX")
            or "",
        }

    def save_dirs(self) -> list[tuple[str, Path]]:
        result: list[tuple[str, Path]] = []
        primary = self.store.save_folder
        if primary is not None:
            result.append(("primary", primary))
        default = self._paths()["default_saves"]
        if default is not None:
            try:
                if not primary or default.resolve() != primary.resolve():
                    result.append(("default", default))
            except OSError:
                result.append(("default", default))
        return result

    def save_files(self) -> list[dict[str, Any]]:
        files: list[dict[str, Any]] = []
        seen: set[str] = set()
        for folder, directory in self.save_dirs():
            if not directory.exists():
                continue
            try:
                children = directory.iterdir()
            except OSError:
                continue
            for path in children:
                try:
                    if not path.is_file() or path.suffix.lower() != ".savegame":
                        continue
                    resolved = str(path.resolve()).lower()
                    if resolved in seen:
                        continue
                    seen.add(resolved)
                    stat = path.stat()
                    files.append(
                        {
                            "folder": folder,
                            "filename": path.name,
                            "name": path.name.split("$", 1)[0],
                            "size": stat.st_size,
                            "mtime": datetime.fromtimestamp(stat.st_mtime).astimezone().isoformat(
                                timespec="seconds"
                            ),
                            "mtime_ts": stat.st_mtime,
                        }
                    )
                except OSError:
                    continue
        files.sort(key=lambda item: item["mtime_ts"], reverse=True)
        return files

    # ------------------------------------------------------------- processes
    def _matching_processes(self) -> list[dict[str, Any]]:
        procs = find_server_processes(self.store.server_dir)
        return procs

    def _managed_alive(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    def running_pids(self) -> list[int]:
        pids: set[int] = set()
        for proc in self._matching_processes():
            if proc.get("pid"):
                pids.add(int(proc["pid"]))
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                pids.add(int(self._proc.pid))
        return sorted(pids)

    def is_running(self) -> bool:
        return bool(self.running_pids())

    # ----------------------------------------------------------------- start
    def start(self) -> dict[str, Any]:
        with self._op_lock:
            server_dir = self.store.server_dir
            if server_dir is None:
                raise RuntimeError("尚未配置服务器目录")
            exe = server_dir / SERVER_EXE
            if not exe.is_file():
                raise RuntimeError(f"没有找到 {exe}")
            if self.is_running():
                raise RuntimeError("服务器已经在运行")
            with self._rcon_lock:
                self._close_rcon_session()

            save_folder = self.store.save_folder
            if save_folder is None:
                raise RuntimeError("尚未配置存档目录")
            try:
                save_folder.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise RuntimeError(f"无法创建存档目录：{exc}") from exc

            settings_path = server_dir / SETTINGS_REL
            engine_path = server_dir / ENGINE_REL
            if not settings_path.exists():
                raise RuntimeError(f"缺少配置文件：{settings_path}")
            if not engine_path.exists():
                raise RuntimeError(f"缺少配置文件：{engine_path}")

            public_ip = self.public_ip_setting()
            if not is_public_ipv4(public_ip):
                raise RuntimeError(
                    f"PublicIP 必须是公网 IPv4（当前为 {public_ip or '空'}）。"
                    "请先在联机页保存正确的公网 IPv4；127.0.0.1 或空值会导致专用服务器自动退出。"
                )

            files = self.save_files()
            if not files:
                self.events.add(
                    "panel",
                    "目前没有存档。服务器仍可启动；首次进服后由房主在 Server Admin 中新建游戏。",
                    "info",
                )

            name = self.server_name_setting()
            env: Optional[dict[str, str]] = None
            popen_extra: dict[str, Any] = {}
            if os.name == "nt":
                args = [
                    str(exe),
                    "-log",
                    "-stdout",
                    "-FullStdOutLogOutput",
                    "-SERVERNAME",
                    name,
                ]
                popen_extra["creationflags"] = subprocess.CREATE_NO_WINDOW
            else:
                wine = find_wine()
                if not wine:
                    raise RuntimeError(
                        "未找到 Wine。请安装 Wine 10.6 或更高版本（支持 Astroneer 加密），"
                        "或设置 ASTRO_WINE 指向 wine 可执行文件。"
                    )
                env = os.environ.copy()
                prefix = (os.environ.get("ASTRO_WINE_PREFIX") or "").strip()
                if prefix:
                    env["WINEPREFIX"] = prefix
                env.setdefault("WINEDEBUG", "-all")
                # Match the invocation used by the community AstroTuxLauncher:
                # Wine + the official launcher with -log.  ServerName comes
                # from AstroServerSettings.ini; -SAVEFOLDER is ignored by
                # 1.47.x and is deliberately not passed a Linux path.
                args = [wine, str(exe), "-log"]
                popen_extra["start_new_session"] = True
            self.events.add("panel", f"正在启动服务器：{name}", "info")
            if os.name != "nt":
                self.events.add("panel", f"Linux/Wine 启动：{wine}", "info")
            proc = subprocess.Popen(
                args,
                cwd=str(server_dir),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                env=env,
                **popen_extra,
            )
            with self._lock:
                self._proc = proc
                self._stdin_handle = proc.stdin
                self._started_at = time.time()
                self._phase = "starting"
                self._rcon_available = False
                self._rcon_error = "等待服务器初始化"
                self._rcon_stats = None
                self._rcon_players = []
                self._initializing = True
            threading.Thread(
                target=self._read_output, args=(proc,), name="astro-stdout", daemon=True
            ).start()
            threading.Thread(
                target=self._wait_process, args=(proc,), name="astro-wait", daemon=True
            ).start()
            self.events.add("panel", f"已启动进程 PID {proc.pid}（工作目录 {server_dir}）", "success")
            return self.status()

    def _read_output(self, proc: subprocess.Popen[bytes]) -> None:
        stream = proc.stdout
        if stream is None:
            return
        try:
            for raw in iter(stream.readline, b""):
                if not raw:
                    break
                text = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                if text:
                    level = "error" if re.search(r"error|fatal|exception", text, re.I) else "info"
                    self.events.add("server", text, level)
        except (OSError, ValueError):
            pass
        finally:
            try:
                stream.close()
            except OSError:
                pass

    def _wait_process(self, proc: subprocess.Popen[bytes]) -> None:
        code = proc.wait()
        time.sleep(0.4)
        still_external = bool(self._matching_processes())
        stdin = None
        with self._lock:
            if self._proc is proc:
                self._proc = None
                stdin = self._stdin_handle
                self._stdin_handle = None
            if not still_external:
                self._phase = "stopped"
                self._started_at = None
                self._rcon_available = False
                self._rcon_error = "服务器未运行"
                self._rcon_stats = None
                self._rcon_players = []
                self._initializing = False
            self._last_exit = {"code": code, "time": utc_now_iso()}
        if stdin is not None:
            try:
                stdin.close()
            except OSError:
                pass
        with self._rcon_lock:
            self._close_rcon_session()
        level = "info" if code == 0 else "error"
        self.events.add("panel", f"服务器进程已退出，退出码 {code}", level)

    # ------------------------------------------------------------------ stop
    def stop(self, *, save: bool = True, force: bool = False) -> dict[str, Any]:
        with self._op_lock:
            if not self.is_running():
                return self.status()
            with self._lock:
                self._phase = "stopping"
            self.events.add("panel", "正在关闭服务器……" if not force else "正在强制关闭服务器……")
            if force:
                self._terminate_tree()
            else:
                cfg = self.rcon_config()
                if cfg["enabled"]:
                    try:
                        with self._rcon_lock:
                            session = self._ensure_rcon_session(cfg)
                            if session is not None and save:
                                try:
                                    session.command(
                                        "SaveGame", expect_response=False, close_after=False
                                    )
                                except RconError as exc:
                                    self.events.add("panel", f"保存命令：{exc}", "warning")
                            session = self._ensure_rcon_session(cfg)
                            if session is not None:
                                try:
                                    session.command("ServerShutdown", expect_response=False)
                                except RconError as exc:
                                    self.events.add("panel", f"关闭命令：{exc}", "warning")
                        self.events.add("panel", "已发送 RCON 关闭请求，等待服务器保存并退出", "info")
                    except RconError as exc:
                        self.events.add("panel", f"RCON 不可用：{exc}", "warning")
                else:
                    self.events.add("panel", "RCON 未启用，无法发送正常关闭请求", "warning")

                deadline = time.time() + 30
                while time.time() < deadline and self.is_running():
                    time.sleep(0.5)
                if self.is_running():
                    self.events.add("panel", "服务器在 30 秒内未退出，改为强制结束进程", "warning")
                    self._terminate_tree()
            deadline = time.time() + 8
            while time.time() < deadline and self.is_running():
                time.sleep(0.25)
            with self._lock:
                if not self.is_running():
                    self._phase = "stopped"
                    self._started_at = None
            with self._rcon_lock:
                self._close_rcon_session()
            self.events.add("panel", "服务器已停止" if not self.is_running() else "关闭超时，请检查进程", "success" if not self.is_running() else "error")
            return self.status()

    def _terminate_tree(self) -> None:
        pids = set(self.running_pids())
        with self._lock:
            proc = self._proc
            if proc is not None:
                pids.add(proc.pid)
        if os.name != "nt" and proc is not None and proc.poll() is None:
            try:
                # Linux starts the Wine process in its own session.  Killing the
                # process group also reaps Wine-spawned child processes that may
                # not carry the AstroServer name in /proc.
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except (OSError, ProcessLookupError):
                pass
        for pid in pids:
            try:
                if os.name == "nt":
                    subprocess.run(
                        ["taskkill", "/PID", str(pid), "/T", "/F"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        creationflags=subprocess.CREATE_NO_WINDOW,
                        timeout=10,
                        check=False,
                    )
                else:
                    os.kill(pid, signal.SIGKILL)
            except (OSError, subprocess.SubprocessError):
                continue

    def restart(self, *, save: bool = True, force: bool = False) -> dict[str, Any]:
        with self._op_lock:
            if self.is_running():
                self.stop(save=save, force=force)
            return self.start()

    def save_now(self) -> RconResult:
        cfg = self.rcon_config()
        if not cfg["enabled"]:
            raise RuntimeError("未配置 ConsolePort，无法发送保存命令")
        if not self.is_running():
            raise RuntimeError("服务器未运行")
        with self._rcon_lock:
            session = self._ensure_rcon_session(cfg)
            if session is None:
                raise RuntimeError("RCON 不可用")
            result = session.command("SaveGame", expect_response=False)
        self.events.add("panel", "已发送保存命令", "info")
        return result

    def send_rcon(self, command: str, timeout: float = 4.0) -> RconResult:
        cfg = self.rcon_config()
        if not cfg["enabled"]:
            raise RuntimeError("未配置 ConsolePort，RCON 不可用")
        if not self.is_running():
            raise RuntimeError("服务器未运行")
        stripped = command.strip().upper()
        if stripped.startswith("DS"):
            stripped = stripped[2:]
        # These commands are accepted without a reply.  Closing the session
        # after sending avoids leaving a late reply in the input stream.
        silent = stripped.split(" ", 1)[0] in {
            "SAVEGAME",
            "LOADGAME",
            "NEWGAME",
            "SERVERSHUTDOWN",
            "SHUTDOWN",
            "RENAMEGAME",
            "DELETEGAME",
            "SETSAVEGAMEINTERVAL",
        }
        with self._rcon_lock:
            session = self._ensure_rcon_session(cfg)
            if session is None:
                raise RuntimeError("RCON 不可用")
            return session.command(command, expect_response=not silent, timeout=timeout)

    # ------------------------------------------------------------------- rcon
    @staticmethod
    def _stats_are_sane(stats: Any) -> bool:
        if not isinstance(stats, dict):
            return False
        max_players = stats.get("maxInGamePlayers")
        online = stats.get("playersInGame")
        known = stats.get("playersKnownToGame")
        if not all(isinstance(v, (int, float)) for v in (max_players, online, known)):
            return False
        return 0 <= max_players <= 256 and 0 <= online <= max_players and 0 <= known <= 100000

    def _rcon_poll(self) -> None:
        if not self.is_running():
            with self._lock:
                self._rcon_available = False
                self._rcon_error = None
                self._rcon_stats = None
                self._rcon_players = []
                self._rcon_updated_at = utc_now_iso()
                self._initializing = False
                self._last_logged_rcon_error = None
            with self._rcon_lock:
                self._close_rcon_session()
            return

        cfg = self.rcon_config()
        if not cfg["enabled"]:
            with self._lock:
                self._rcon_available = False
                self._rcon_error = "未配置 ConsolePort，远程管理不可用"
                self._rcon_stats = None
                self._rcon_players = []
                self._rcon_updated_at = utc_now_iso()
                self._phase = "running"
                self._initializing = False
            with self._rcon_lock:
                self._close_rcon_session()
            return

        try:
            with self._rcon_lock:
                session = self._ensure_rcon_session(cfg)
                if session is None:
                    raise RconError("RCON 未启用")
                stats_result = session.command("ServerStatistics", timeout=2.5)
                stats = stats_result.data
                players_result = session.command("ListPlayers", timeout=2.5)
                player_data = players_result.data
                players = player_data.get("playerInfo", []) if isinstance(player_data, dict) else []
                if not isinstance(players, list):
                    players = []
        except RconError as exc:
            message = str(exc)
            is_expected = "连接被拒绝" in message or "关闭" in message
            with self._lock:
                self._rcon_available = False
                self._rcon_error = message
                self._initializing = is_expected
                if message != self._last_logged_rcon_error and not is_expected:
                    self.events.add("rcon", message, "warning")
                self._last_logged_rcon_error = message
                self._rcon_updated_at = utc_now_iso()
            with self._rcon_lock:
                self._close_rcon_session()
            return

        if not self._stats_are_sane(stats):
            with self._lock:
                self._rcon_available = True
                self._rcon_error = None
                self._initializing = True
                self._rcon_updated_at = utc_now_iso()
            return

        with self._lock:
            self._rcon_available = True
            self._rcon_error = None
            self._rcon_stats = stats
            self._rcon_players = players
            self._rcon_updated_at = utc_now_iso()
            self._initializing = False
            self._phase = "running"
            if self._last_logged_rcon_error is not None:
                self.events.add("rcon", "RCON 已连接", "success")
            self._last_logged_rcon_error = None

    def _monitor_loop(self) -> None:
        while not self._stop_monitor.wait(self.MONITOR_GRACE):
            try:
                self._rcon_poll()
            except Exception as exc:  # pragma: no cover - defensive monitor guard
                self.events.add("panel", f"监控线程异常：{exc}", "error")
            self._stop_monitor.wait(max(0.2, self.POLL_INTERVAL - self.MONITOR_GRACE))

    def force_refresh(self) -> None:
        self._rcon_poll()

    # ----------------------------------------------------------------- status
    def status(self) -> dict[str, Any]:
        procs = self._matching_processes()
        with self._lock:
            managed = self._proc is not None and self._proc.poll() is None
            pid = self._proc.pid if managed else None
            started_at = self._started_at if managed else None
            phase = self._phase
            rcon_available = self._rcon_available
            rcon_error = self._rcon_error
            stats = self._rcon_stats
            players = list(self._rcon_players)
            updated_at = self._rcon_updated_at
            last_exit = dict(self._last_exit) if self._last_exit else None
            initializing = self._initializing
        running = bool(procs) or managed
        if running and not managed and phase == "stopped":
            phase = "external"
        if not running:
            phase = "stopped"
        game_proc = next((p for p in procs if "shipping" in (p.get("name") or "").lower()), None)
        game_pid = game_proc.get("pid") if game_proc else None
        if game_pid is None and procs:
            game_pid = procs[0].get("pid")
        uptime_seconds = int(time.time() - started_at) if started_at and running else None
        cfg = self.rcon_config()
        return {
            "running": running,
            "managed": managed,
            "external": running and not managed,
            "phase": phase,
            "initializing": initializing,
            "pid": pid,
            "game_pid": game_pid,
            "pids": [p.get("pid") for p in procs],
            "started_at": datetime.fromtimestamp(started_at).astimezone().isoformat(timespec="seconds")
            if started_at
            else None,
            "uptime_seconds": uptime_seconds,
            "last_exit": last_exit,
            "rcon": {
                "available": rcon_available if running else False,
                "error": rcon_error,
                "enabled": cfg["enabled"],
                "port": cfg["port"] or None,
                "password_set": bool(cfg["password"]),
                "stats": stats,
                "players": players,
                "updated_at": updated_at,
            },
        }

    def shutdown(self) -> None:
        """Stop our managed server cleanly when the panel process exits."""
        with self._lock:
            managed = self._proc is not None and self._proc.poll() is None
        if managed:
            try:
                self.stop(save=True)
            except Exception:
                pass
        self._stop_monitor.set()
