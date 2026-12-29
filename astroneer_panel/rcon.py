"""Minimal client for the Astroneer dedicated server RCON socket.

The server exposes a plain TCP socket.  A client optionally writes the
ConsolePassword, then newline terminated commands, and receives JSON (or a
debug text line) back.  The password prompt is not answered, so sending the
password and the first command together is fine.
"""

from __future__ import annotations

import json
import socket
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Optional

MAX_LINE = 8 * 1024 * 1024


class RconError(Exception):
    pass


@dataclass
class RconResult:
    ok: bool
    raw: str = ""
    data: Any = None
    no_response: bool = False
    elapsed_ms: int = 0
    extra: list[Any] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "raw": self.raw,
            "data": self.data,
            "no_response": self.no_response,
            "elapsed_ms": self.elapsed_ms,
            "extra": self.extra,
        }


class RconClient:
    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 39001,
        password: str = "",
        timeout: float = 4.0,
    ):
        if not (1 <= int(port) <= 65535):
            raise RconError("RCON 端口必须在 1-65535 之间")
        self.host = host or "127.0.0.1"
        self.port = int(port)
        self.password = password or ""
        self.timeout = float(timeout)

    # ------------------------------------------------------------------ wire
    def _connect(self, timeout: Optional[float] = None) -> socket.socket:
        try:
            sock = socket.create_connection((self.host, self.port), timeout=timeout or self.timeout)
        except ConnectionRefusedError as exc:
            raise RconError("RCON 连接被拒绝（服务器未启动、端口未配置或被防火墙拦截）") from exc
        except socket.timeout as exc:
            raise RconError("连接 RCON 超时") from exc
        except OSError as exc:
            raise RconError(f"无法连接 RCON：{exc}") from exc
        sock.settimeout(timeout or self.timeout)
        return sock

    @staticmethod
    def _read_line(sock: socket.socket, deadline: float) -> tuple[Optional[bytes], bool]:
        """Read up to one CRLF/LF. Return (line, timed_out)."""
        buffer = bytearray()
        while True:
            remaining = deadline - time.time()
            if remaining <= 0:
                return (bytes(buffer) if buffer else None), True
            sock.settimeout(min(remaining, 0.5))
            try:
                chunk = sock.recv(65536)
            except socket.timeout:
                continue
            except OSError as exc:
                raise RconError(f"读取 RCON 响应失败：{exc}") from exc
            if not chunk:
                return (bytes(buffer) if buffer else None), False
            buffer.extend(chunk)
            if len(buffer) > MAX_LINE:
                raise RconError("RCON 响应过大")
            if b"\n" in chunk:
                line, _sep, rest = bytes(buffer).partition(b"\n")
                # Commands in this panel are one-shot; discard an accidental
                # second line but expose it to the caller for diagnostics.
                return line.rstrip(b"\r"), False

    @staticmethod
    def _decode(data: bytes) -> str:
        return data.decode("utf-8", errors="replace").strip()

    @staticmethod
    def _parse(text: str) -> tuple[Any, list[Any]]:
        items: list[Any] = []
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                items.append(json.loads(line))
            except ValueError:
                items.append(line)
        if not items:
            return None, []
        return items[0], items[1:]

    # --------------------------------------------------------------- command
    def command(
        self,
        command: str,
        *,
        expect_response: bool = True,
        timeout: Optional[float] = None,
    ) -> RconResult:
        command = command.strip()
        if not command:
            raise RconError("命令不能为空")
        if "\n" in command or "\r" in command:
            raise RconError("一次只能发送一条命令")
        if not command.upper().startswith("DS"):
            command = "DS" + command
        if "\n" in self.password or "\r" in self.password:
            raise RconError("RCON 密码不能包含换行")

        started = time.time()
        limit = timeout or self.timeout
        sock = self._connect(timeout=limit)
        try:
            payload = bytearray()
            if self.password:
                payload.extend(self.password.encode("utf-8"))
                payload.extend(b"\n")
            payload.extend(command.encode("utf-8"))
            payload.extend(b"\n")
            try:
                sock.sendall(payload)
            except OSError as exc:
                raise RconError(f"发送 RCON 命令失败：{exc}") from exc

            line, timed_out = self._read_line(sock, time.time() + limit)
            elapsed = int((time.time() - started) * 1000)
            if line is None:
                if expect_response:
                    if timed_out:
                        raise RconError("等待 RCON 响应超时")
                    raise RconError("RCON 连接已关闭，请检查 ConsolePassword")
                return RconResult(ok=True, no_response=True, elapsed_ms=elapsed)
            text = self._decode(line)
            if expect_response and text == "":
                raise RconError("RCON 返回了空响应，请检查 ConsolePassword")
            data, extra = self._parse(text)
            return RconResult(
                ok=True,
                raw=text,
                data=data,
                no_response=False,
                elapsed_ms=elapsed,
                extra=extra,
            )
        finally:
            try:
                sock.close()
            except OSError:
                pass

    def command_silent(self, command: str, wait: float = 1.2) -> RconResult:
        """Send a command that normally does not answer (save/load/shutdown)."""
        return self.command(command, expect_response=False, timeout=wait)

    def test(self) -> RconResult:
        return self.command("ServerStatistics", timeout=min(self.timeout, 3.0))


class RconSession:
    """A persistent RCON connection.

    The dedicated server only handles one RCON client at a time.  The panel
    uses this session for its monitor and commands so it does not churn
    connections and collide with itself.  Silent commands (save, load,
    shutdown) deliberately close the session after sending; their late or
    missing reply must never be mistaken for the answer to the next command.
    """

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 39001,
        password: str = "",
        timeout: float = 4.0,
    ):
        self.host = host or "127.0.0.1"
        self.port = int(port)
        self.password = password or ""
        self.timeout = float(timeout)
        self._sock: Optional[socket.socket] = None
        self._buffer = b""
        self._lock = threading.Lock()

    # ------------------------------------------------------------- connection
    def close(self) -> None:
        with self._lock:
            self._close_locked()

    def _close_locked(self) -> None:
        sock = self._sock
        self._sock = None
        self._buffer = b""
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

    def _ensure_locked(self) -> None:
        if self._sock is not None:
            return
        try:
            sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        except ConnectionRefusedError as exc:
            raise RconError("RCON 连接被拒绝（服务器未启动、端口未配置或被防火墙拦截）") from exc
        except socket.timeout as exc:
            raise RconError("连接 RCON 超时") from exc
        except OSError as exc:
            raise RconError(f"无法连接 RCON：{exc}") from exc
        sock.settimeout(self.timeout)
        if self.password:
            try:
                sock.sendall((self.password + "\n").encode("utf-8"))
            except OSError as exc:
                try:
                    sock.close()
                except OSError:
                    pass
                raise RconError(f"发送 RCON 密码失败：{exc}") from exc
        self._sock = sock
        self._buffer = b""

    def _read_line_locked(self, timeout: Optional[float] = None) -> str:
        deadline = time.time() + (timeout or self.timeout)
        while True:
            if b"\n" in self._buffer:
                line, _sep, self._buffer = self._buffer.partition(b"\n")
                line = line.rstrip(b"\r")
                if line == b"":
                    # Some server versions leave a trailing CRLF after a JSON
                    # response.  It is not a command result.
                    if time.time() >= deadline:
                        raise RconError("等待 RCON 响应超时")
                    continue
                return line.decode("utf-8", errors="replace")
            sock = self._sock
            if sock is None:
                raise RconError("RCON 连接已关闭")
            remaining = deadline - time.time()
            if remaining <= 0:
                raise RconError("等待 RCON 响应超时")
            sock.settimeout(min(remaining, 0.5))
            try:
                chunk = sock.recv(65536)
            except socket.timeout:
                continue
            except OSError as exc:
                raise RconError(f"读取 RCON 响应失败：{exc}") from exc
            if not chunk:
                raise RconError("RCON 连接已关闭，请检查 ConsolePassword")
            self._buffer += chunk
            if len(self._buffer) > MAX_LINE:
                raise RconError("RCON 响应过大")

    # ---------------------------------------------------------------- command
    def command(
        self,
        command: str,
        *,
        expect_response: bool = True,
        timeout: Optional[float] = None,
        close_after: bool = True,
    ) -> RconResult:
        command = command.strip()
        if not command:
            raise RconError("命令不能为空")
        if "\n" in command or "\r" in command:
            raise RconError("一次只能发送一条命令")
        if not command.upper().startswith("DS"):
            command = "DS" + command

        with self._lock:
            last_error: Optional[Exception] = None
            for attempt in range(2):
                started = time.time()
                try:
                    self._ensure_locked()
                    sock = self._sock
                    if sock is None:
                        raise RconError("RCON 连接已关闭")
                    try:
                        sock.sendall((command + "\n").encode("utf-8"))
                    except OSError as exc:
                        raise RconError(f"发送 RCON 命令失败：{exc}") from exc
                    if not expect_response:
                        # Do not leave an unexpected/late answer in the stream.
                        if close_after:
                            self._close_locked()
                        return RconResult(
                            ok=True,
                            no_response=True,
                            elapsed_ms=int((time.time() - started) * 1000),
                        )
                    text = self._read_line_locked(timeout)
                    if text == "":
                        raise RconError("RCON 返回了空响应，请检查 ConsolePassword")
                    data, extra = RconClient._parse(text)
                    return RconResult(
                        ok=True,
                        raw=text.strip(),
                        data=data,
                        extra=extra,
                        elapsed_ms=int((time.time() - started) * 1000),
                    )
                except RconError as exc:
                    last_error = exc
                    self._close_locked()
                    if attempt == 0:
                        time.sleep(0.12)
                        continue
            raise last_error if last_error else RconError("RCON 命令失败")


def parse_bool_response(result: RconResult) -> bool:
    if isinstance(result.data, dict):
        return bool(result.data.get("status"))
    return False
