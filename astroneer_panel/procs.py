"""Process discovery helpers for Windows and Linux.

The panel launches ``AstroServer.exe``; on Windows that wrapper in turn starts
``AstroServer-Win64-Shipping.exe``.  On Linux the same official Windows server
is launched through Wine, so the game processes appear as ordinary Linux
processes with Windows executable names/paths in their command lines.  The
wrapping process can exit before its child and the panel can be restarted while
a server is still running, so matching is based on executable paths rather
than trusting only the Popen handle.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Optional

_SERVER_NAMES = {"astroserver.exe", "astroserver-win64-shipping.exe"}
_NAME_RE = re.compile(r"(?:^|[\\\\/])astroserver(?:-win64-shipping)?\.exe$", re.IGNORECASE)

if os.name == "nt":  # pragma: no branch - one branch per platform
    import ctypes
    from ctypes import wintypes

    class _PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    def _query_process_path(pid: int) -> str:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        handle = kernel32.OpenProcess(0x1000, False, int(pid))  # QUERY_LIMITED_INFORMATION
        if not handle:
            return ""
        try:
            buffer = ctypes.create_unicode_buffer(32768)
            size = wintypes.DWORD(len(buffer))
            if kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
                return buffer.value
            return ""
        finally:
            kernel32.CloseHandle(handle)

    def list_processes() -> list[dict[str, Any]]:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
        kernel32.Process32FirstW.restype = wintypes.BOOL
        kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
        kernel32.Process32NextW.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

        snapshot = kernel32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
        if snapshot == wintypes.HANDLE(-1).value:
            return []
        entries: list[dict[str, Any]] = []
        try:
            entry = _PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
            ok = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
            while ok:
                name = entry.szExeFile
                if name.lower() in _SERVER_NAMES:
                    entries.append(
                        {
                            "pid": int(entry.th32ProcessID),
                            "parent_pid": int(entry.th32ParentProcessID),
                            "name": name,
                            "path": _query_process_path(entry.th32ProcessID),
                        }
                    )
                ok = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
        finally:
            kernel32.CloseHandle(snapshot)
        return entries

else:
    # ------------------------------------------------------------- Linux /proc
    def _read_text(path: str) -> str:
        try:
            return Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    def _cmdline(pid: int) -> list[str]:
        text = _read_text(f"/proc/{pid}/cmdline")
        if not text:
            return []
        return [part for part in text.split("\0") if part]

    def _cwd(pid: int) -> str:
        try:
            return os.readlink(f"/proc/{pid}/cwd")
        except OSError:
            return ""

    def _ppid(pid: int) -> int:
        stat = _read_text(f"/proc/{pid}/stat")
        if not stat:
            return 0
        # The comm field may contain spaces and parentheses; take the final
        # ')' before parsing fields 3 onward.
        end = stat.rfind(")")
        if end < 0:
            return 0
        fields = stat[end + 2 :].split()
        try:
            return int(fields[1])
        except (IndexError, ValueError):
            return 0

    def _wine_path(token: str, cwd: str) -> str:
        """Turn a Windows path printed by Wine into a usable POSIX path.

        Wine's ``Z:`` drive maps the Linux root.  Other drive letters normally
        map into the Wine prefix; resolve them through ``dosdevices`` when
        possible.  The caller only uses this for prefix matching, so an
        unresolved drive is returned unchanged rather than treated as a
        failure.
        """
        text = token.strip().strip('"').strip("'")
        match = re.match(r"^([A-Za-z]):[\\/](.*)$", text)
        if match:
            drive = match.group(1).lower()
            rest = match.group(2).replace("\\", "/")
            if drive == "z":
                return "/" + rest.lstrip("/")
            prefix = os.environ.get("WINEPREFIX") or str(Path.home() / ".wine")
            link = Path(prefix) / "dosdevices" / f"{drive}:"
            try:
                if link.exists():
                    return os.path.normpath(str(link.resolve() / rest))
            except OSError:
                pass
            return text
        text = text.replace("\\", "/")
        if text.startswith("/"):
            return os.path.normpath(text)
        if cwd:
            return os.path.normpath(os.path.join(cwd, text))
        return text

    def list_processes() -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        try:
            pids = sorted(int(name) for name in os.listdir("/proc") if name.isdigit())
        except OSError:
            return []
        for pid in pids:
            if pid == os.getpid():
                continue
            cmdline = _cmdline(pid)
            if not cmdline:
                continue
            name = ""
            path = ""
            cwd = _cwd(pid)
            for token in cmdline:
                base = token.strip('"').replace("\\", "/").rsplit("/", 1)[-1]
                if base.lower() in _SERVER_NAMES:
                    name = base
                    path = _wine_path(token, cwd)
                    break
            if not name:
                # Wine sometimes keeps the executable only in the command line
                # as part of a quoted argument; fall back to searching each
                # token rather than the joined string (which would lose the
                # directory prefix needed for path matching).
                for token in cmdline:
                    if _NAME_RE.search(token):
                        name = token.strip('"').replace("\\", "/").rsplit("/", 1)[-1]
                        path = _wine_path(token, cwd)
                        break
            if not name:
                continue
            entries.append(
                {
                    "pid": pid,
                    "parent_pid": _ppid(pid),
                    "name": name,
                    "path": path,
                }
            )
        return entries


def find_server_processes(server_dir: Optional[Path]) -> list[dict[str, Any]]:
    if server_dir is None:
        return []
    try:
        prefix = str(Path(server_dir).resolve()).lower().replace("\\", "/").rstrip("/")
    except OSError:
        prefix = str(server_dir).lower().replace("\\", "/").rstrip("/")
    matched: list[dict[str, Any]] = []
    for proc in list_processes():
        path = (proc.get("path") or "").lower().replace("\\", "/")
        if path and (path == prefix or path.startswith(prefix + "/")):
            matched.append(proc)
    return matched
