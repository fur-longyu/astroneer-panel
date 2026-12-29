"""IPv6 discovery, DNS checks, dynamic DNS and AstroBridge packaging."""

from __future__ import annotations

import ipaddress
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from .config_service import (
    MODE_BRIDGE,
    MODE_DIRECT,
    public_ip_for_mode,
    read_config,
    save_config,
)
from .ini import IniFile
from .netinfo import fetch_external_ipv4, normalize_public_ipv4
from .server import ServerManager
from .state import StateStore

CLIENT_EXE_NAME = "AstroBridge.exe"
_SUFFIX_ORIGIN = {0: "Other", 1: "Manual", 2: "WellKnown", 3: "Dhcp", 4: "Link", 5: "Random"}
_PREFIX_ORIGIN = {0: "Other", 1: "Manual", 2: "WellKnown", 3: "Dhcp", 4: "RouterAdvertisement"}


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _run_ps(script: str, timeout: float = 6.0) -> str:
    if os.name != "nt":
        return ""
    exe = shutil.which("powershell.exe") or shutil.which("powershell")
    if not exe:
        return ""
    try:
        script = (
            "$OutputEncoding=[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
            + script
        )
        result = subprocess.run(
            [exe, "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            timeout=timeout,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            check=False,
        )
        return result.stdout.decode("utf-8-sig", errors="replace")
    except (OSError, subprocess.SubprocessError):
        return ""


def _linux_local_ipv6() -> list[dict[str, Any]]:
    """Read global IPv6 addresses from Linux's /proc/net/if_inet6."""
    entries: list[dict[str, Any]] = []
    try:
        lines = Path("/proc/net/if_inet6").read_text(encoding="ascii", errors="replace").splitlines()
    except OSError:
        return entries
    for line in lines:
        parts = line.split()
        if len(parts) < 6:
            continue
        address_hex, ifindex, _prefix_len, _scope, flags_hex, interface = parts[:6]
        try:
            ip = ipaddress.IPv6Address(bytes.fromhex(address_hex))
            flags = int(flags_hex, 16)
        except ValueError:
            continue
        if ip.is_loopback or ip.is_link_local or not ip.is_global:
            continue
        if flags & 0x40:  # IFA_F_TENTATIVE
            continue
        temporary = bool(flags & 0x01)  # IFA_F_TEMPORARY
        try:
            interface_name = socket.if_indextoname(int(ifindex))
        except OSError:
            interface_name = interface
        entries.append(
            {
                "address": str(ip),
                "interface": interface_name,
                "prefix_origin": "",
                "suffix_origin": "Random" if temporary else "",
                "temporary": temporary,
                "skip_as_source": False,
            }
        )
    return entries


def local_ipv6_addresses() -> list[dict[str, Any]]:
    """Return preferred non-link-local IPv6 addresses, with stable ones first."""
    entries: list[dict[str, Any]] = []
    if os.name != "nt":
        entries = _linux_local_ipv6()
    else:
        script = (
            "Get-NetIPAddress -AddressFamily IPv6 -AddressState Preferred -ErrorAction SilentlyContinue "
            "| Select-Object IPAddress,InterfaceAlias,PrefixOrigin,SuffixOrigin,SkipAsSource "
            "| ConvertTo-Json -Compress"
        )
        raw = _run_ps(script)
        data: Any = None
        if raw.strip():
            try:
                data = json.loads(raw)
            except ValueError:
                data = None
        if isinstance(data, dict):
            data = [data]
        if isinstance(data, list):
            for item in data:
                try:
                    address = str(item.get("IPAddress") or "")
                    ip = ipaddress.IPv6Address(address)
                    if ip.is_link_local or ip.is_loopback or not ip.is_global:
                        continue
                    suffix_raw = item.get("SuffixOrigin")
                    prefix_raw = item.get("PrefixOrigin")
                    if isinstance(suffix_raw, (int, float)):
                        suffix_origin = _SUFFIX_ORIGIN.get(int(suffix_raw), str(suffix_raw))
                    else:
                        suffix_origin = str(suffix_raw or "")
                    if isinstance(prefix_raw, (int, float)):
                        prefix_origin = _PREFIX_ORIGIN.get(int(prefix_raw), str(prefix_raw))
                    else:
                        prefix_origin = str(prefix_raw or "")
                    entries.append(
                        {
                            "address": str(ip),
                            "interface": item.get("InterfaceAlias") or "",
                            "prefix_origin": prefix_origin,
                            "suffix_origin": suffix_origin,
                            "temporary": suffix_origin.lower() == "random",
                            "skip_as_source": bool(item.get("SkipAsSource")),
                        }
                    )
                except (ValueError, TypeError):
                    continue

    if not entries:
        try:
            infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET6)
        except OSError:
            infos = []
        for info in infos:
            try:
                ip = ipaddress.IPv6Address(str(info[4][0]).split("%", 1)[0])
                if ip.is_link_local or ip.is_loopback or not ip.is_global:
                    continue
                entries.append(
                    {
                        "address": str(ip),
                        "interface": "",
                        "prefix_origin": "",
                        "suffix_origin": "",
                        "temporary": False,
                        "skip_as_source": False,
                    }
                )
            except ValueError:
                continue

    seen: set[str] = set()
    unique: list[dict[str, Any]] = []
    for entry in entries:
        if entry["address"] in seen:
            continue
        seen.add(entry["address"])
        unique.append(entry)

    def rank(entry: dict[str, Any]) -> tuple[int, int]:
        if entry.get("temporary"):
            stability = 3
        elif str(entry.get("suffix_origin")).lower() == "dhcp":
            stability = 0
        elif str(entry.get("suffix_origin")).lower() == "link":
            stability = 1
        else:
            stability = 2
        return (stability, 1 if entry.get("skip_as_source") else 0)

    unique.sort(key=rank)
    return unique


def fetch_external_ipv6(timeout: float = 4.0) -> Optional[str]:
    urls = ["https://api6.ipify.org", "https://v6.ident.me"]
    for url in urls:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "AstroneerPanel/1.0"})
            with urllib.request.urlopen(req, timeout=timeout) as response:
                text = response.read(128).decode("ascii", errors="ignore").strip()
            ip = ipaddress.IPv6Address(text)
            if ip.is_global:
                return str(ip)
        except (OSError, ValueError, urllib.error.URLError):
            continue
    return None


def resolve_domain(domain: str) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {"aaaa": [], "a": []}
    if not domain:
        return result
    try:
        infos = socket.getaddrinfo(domain, None, socket.AF_INET6, socket.SOCK_DGRAM)
        result["aaaa"] = sorted({str(ipaddress.IPv6Address(i[4][0].split("%", 1)[0])) for i in infos})
    except (OSError, socket.gaierror, ValueError):
        pass
    try:
        infos = socket.getaddrinfo(domain, None, socket.AF_INET, socket.SOCK_DGRAM)
        result["a"] = sorted({str(ipaddress.IPv4Address(i[4][0])) for i in infos})
    except (OSError, socket.gaierror, ValueError):
        pass
    return result


def validate_domain(domain: str) -> bool:
    domain = (domain or "").strip().rstrip(".")
    if not domain or len(domain) > 253:
        return False
    label = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    return bool(re.fullmatch(rf"{label}(?:\.{label})+", domain))


def select_preferred_ipv6(
    entries: list[dict[str, Any]], external: Optional[str]
) -> Optional[str]:
    """Choose a stable address on the interface that actually reaches the internet."""
    if not entries:
        return external
    if external:
        try:
            network = ipaddress.IPv6Network((external, 64), strict=False)
        except ValueError:
            network = None
        exact = next((entry for entry in entries if entry.get("address") == external), None)
        if exact is not None:
            interface = exact.get("interface") or ""
            for entry in entries:
                if entry.get("temporary") or entry.get("interface") != interface:
                    continue
                try:
                    if network is not None and ipaddress.IPv6Address(entry["address"]) in network:
                        return entry["address"]
                except ValueError:
                    continue
        # Not present locally usually means NAT66 or a privacy address that is
        # not visible through the same API.  The address the internet sees is
        # still the one that must be published.
        return external
    stable = [entry for entry in entries if not entry.get("temporary")]
    return (stable[0] if stable else entries[0]).get("address")


def parallel_timed(calls: dict[str, Any], timeout: float = 3.5) -> dict[str, Any]:
    """Run zero-argument callables concurrently, returning defaults on timeout.

    DNS lookups cannot be given a timeout through the socket API on Windows,
    so they run in daemon threads.  A slow lookup returns its default after
    *timeout* seconds and finishes harmlessly in the background.
    """
    results: dict[str, Any] = {}
    threads: list[threading.Thread] = []

    def runner(name: str, function: Any) -> None:
        try:
            results[name] = function()
        except Exception:
            results[name] = None

    for name, function in calls.items():
        thread = threading.Thread(target=runner, args=(name, function), daemon=True)
        thread.start()
        threads.append(thread)
    deadline = time.time() + timeout
    for thread in threads:
        remaining = deadline - time.time()
        if remaining > 0:
            thread.join(remaining)
    out: dict[str, Any] = {}
    for name in calls:
        out[name] = results.get(name)
    return out


def _linux_udp_bindings(port: int) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for table, family in (("/proc/net/udp", socket.AF_INET), ("/proc/net/udp6", socket.AF_INET6)):
        try:
            lines = Path(table).read_text(encoding="ascii", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines[1:]:
            parts = line.split()
            if len(parts) < 10:
                continue
            try:
                address_hex, port_hex = parts[1].split(":")
                if int(port_hex, 16) != int(port):
                    continue
                if family == socket.AF_INET:
                    address = str(ipaddress.IPv4Address(struct.pack("<I", int(address_hex, 16))))
                else:
                    raw = bytes.fromhex(address_hex)
                    if len(raw) != 16:
                        continue
                    # Linux prints IPv6 addresses as four little-endian words.
                    address = str(
                        ipaddress.IPv6Address(
                            b"".join(raw[index : index + 4][::-1] for index in range(0, 16, 4))
                        )
                    )
            except (ValueError, OSError):
                continue
            result.append({"address": address, "port": int(port), "pid": 0})
    return result


def udp_bindings(port: int) -> list[dict[str, Any]]:
    if os.name != "nt":
        return _linux_udp_bindings(port)
    script = (
        f"Get-NetUDPEndpoint -LocalPort {int(port)} -ErrorAction SilentlyContinue "
        "| Select-Object LocalAddress,LocalPort,OwningProcess | ConvertTo-Json -Compress"
    )
    raw = _run_ps(script)
    if not raw.strip():
        return []
    try:
        data = json.loads(raw)
    except ValueError:
        return []
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        return []
    result = []
    for item in data:
        result.append(
            {
                "address": str(item.get("LocalAddress") or ""),
                "port": int(item.get("LocalPort") or 0),
                "pid": int(item.get("OwningProcess") or 0),
            }
        )
    return result


class NetworkService:
    def __init__(self, store: StateStore, manager: ServerManager, project_dir: Path):
        self.store = store
        self.manager = manager
        self.project_dir = Path(project_dir)
        self._lock = threading.Lock()
        self._cache: Optional[dict[str, Any]] = None
        self._cache_at = 0.0
        self._ddns_last: Optional[dict[str, Any]] = None
        self._ddns_last_ts = 0.0
        self._external: Optional[str] = None
        self._external_at = 0.0
        self._external4: Optional[str] = None
        self._external4_at = 0.0
        self._local6: Optional[list[dict[str, Any]]] = None
        self._local6_at = 0.0

    # ------------------------------------------------------------- IPv6 / DNS
    @staticmethod
    def _refresh_due(value: Optional[str], fetched_at: float, force: bool) -> bool:
        if force or fetched_at <= 0:
            return True
        # Retry failed lookups sooner than successful ones, but do not hit the
        # external service on every status poll when the host has no IPv6 (or
        # the lookup endpoint is unreachable).
        return time.time() - fetched_at > (300 if value else 60)

    def external_ipv4(self, force: bool = False) -> Optional[str]:
        if self._refresh_due(self._external4, self._external4_at, force):
            self._external4 = fetch_external_ipv4()
            self._external4_at = time.time()
        return self._external4

    def external_ipv6(self, force: bool = False) -> Optional[str]:
        if self._refresh_due(self._external, self._external_at, force):
            self._external = fetch_external_ipv6()
            self._external_at = time.time()
        return self._external

    def local6(self, force: bool = False) -> list[dict[str, Any]]:
        if force or self._local6 is None or time.time() - self._local6_at > 30:
            self._local6 = local_ipv6_addresses()
            self._local6_at = time.time()
        return list(self._local6)

    def preferred_ipv6(self, force_external: bool = False) -> Optional[str]:
        external = self.external_ipv6(force_external)
        return select_preferred_ipv6(self.local6(), external)

    # ---------------------------------------------------------------- network
    def snapshot(self, force: bool = False) -> dict[str, Any]:
        with self._lock:
            if (
                not force
                and self._cache is not None
                and time.time() - self._cache_at < 20
            ):
                return self._cache

        state = self.store.state
        domain = (state.get("public_domain") or "").strip()
        mode = state.get("connection_mode") or MODE_DIRECT
        game_port = self.manager.game_port() or 7777
        config = read_config(self.store, self.manager)
        status = self.manager.status()
        calls: dict[str, Any] = {
            "local6": lambda: self.local6(force=force),
            "external": lambda: self.external_ipv6(force=force),
            "external4": lambda: self.external_ipv4(force=force),
        }
        if domain:
            calls["dns"] = lambda: resolve_domain(domain)
        resolved = parallel_timed(calls, timeout=3.5)
        local6 = resolved.get("local6") or []
        external = resolved.get("external")
        external4 = resolved.get("external4")
        records = resolved.get("dns") or {"aaaa": [], "a": []}
        public_ip_setting = self.manager.public_ip_setting()
        configured_public_ipv4 = str(state.get("public_ipv4") or "").strip()
        public_ipv4 = configured_public_ipv4 or str(external4 or "")
        expected_public_ip = "127.0.0.1" if mode == MODE_BRIDGE else public_ipv4
        bindings = udp_bindings(game_port) if status["running"] else []
        ipv6_binding = any(
            b["address"] in {"::", "0:0:0:0:0:0:0:0"} for b in bindings
        )
        ipv4_binding = any(b["address"] in {"0.0.0.0", "127.0.0.1"} for b in bindings)
        local_addresses = {e["address"] for e in local6}
        all_known = set(local_addresses)
        if external:
            all_known.add(external)
        recommended_ipv6 = select_preferred_ipv6(local6, external) or ""
        dns_matches = sorted(set(records["aaaa"]) & all_known)
        if not records["aaaa"]:
            dns_status = "fail"
            dns_message = "域名没有 AAAA 记录"
        elif dns_matches:
            dns_status = "ok"
            dns_message = "AAAA 记录与这台服务器的 IPv6 匹配"
        elif external:
            dns_status = "warn"
            dns_message = "AAAA 记录与服务器当前 IPv6 不匹配，请检查 DDNS"
        else:
            dns_status = "warn"
            dns_message = "无法确认 AAAA 记录是否指向本机（外网 IPv6 探测失败）"

        engine_ipv6 = bool(config["engine"].get("ipv6_enabled"))
        checks: list[dict[str, Any]] = []

        checks.append(
            {
                "id": "server_ipv6",
                "label": "服务器端 IPv6 已启用",
                "ok": engine_ipv6,
                "status": "ok" if engine_ipv6 else "fail",
                "detail": "Engine.ini 的 net.DisableIPv6=0"
                if engine_ipv6
                else "请到配置页启用 IPv6，保存后重启服务器",
            }
        )
        if status["running"]:
            checks.append(
                {
                    "id": "udp6",
                    "label": f"UDP {game_port} 正在 IPv6 监听",
                    "ok": ipv6_binding,
                    "status": "ok" if ipv6_binding else "fail",
                    "detail": ("已绑定 [::]")
                    if ipv6_binding
                    else ("当前只看到 IPv4 监听，重启后仍未启用 IPv6" if ipv4_binding else "没有找到监听端口"),
                }
            )
        else:
            checks.append(
                {
                    "id": "udp6",
                    "label": f"UDP {game_port} IPv6 监听",
                    "ok": False,
                    "status": "wait",
                    "detail": "服务器未运行，启动后再检测",
                }
            )
        checks.append(
            {
                "id": "public_ip",
                "label": "PublicIP 已设置为公网 IPv4" if mode != MODE_BRIDGE else "PublicIP 已按桥接模式设置",
                "ok": public_ip_setting == expected_public_ip and bool(expected_public_ip),
                "status": "ok" if public_ip_setting == expected_public_ip and expected_public_ip else "fail",
                "detail": (
                    f"当前为 {public_ip_setting or '(空)'}，应为 {expected_public_ip or '(无法获取公网 IPv4，请手动填写)'}"
                ),
            }
        )
        if mode == MODE_BRIDGE or domain:
            checks.append(
                {
                    "id": "domain",
                    "label": "联机域名",
                    "ok": bool(domain),
                    "status": "ok" if domain else "fail",
                    "detail": domain or "尚未填写联机域名",
                }
            )
        else:
            checks.append(
                {
                    "id": "domain",
                    "label": "IPv6 域名（可选）",
                    "ok": True,
                    "status": "ok",
                    "detail": "原生 IPv6 模式不依赖域名；填写后可检查 AAAA 并提供 DDNS",
                }
            )
        if domain:
            checks.append(
                {
                    "id": "aaaa",
                    "label": "域名 AAAA 记录",
                    "ok": dns_status == "ok",
                    "status": dns_status,
                    "detail": dns_message,
                    "records": records["aaaa"],
                }
            )
        if status["running"]:
            server_url = ((status.get("rcon") or {}).get("stats") or {}).get("serverURL") or ""
            expected_url = f"{expected_public_ip}:{game_port}"
            checks.append(
                {
                    "id": "server_url",
                    "label": "服务器公告地址",
                    "ok": server_url == expected_url,
                    "status": "ok" if server_url == expected_url else "warn",
                    "detail": f"RCON 读到：{server_url or '尚未读取到'}；期望：{expected_url}",
                }
            )
        if mode == MODE_BRIDGE:
            checks.append(
                {
                    "id": "bridge",
                    "label": "AstroBridge 客户端（旧版）",
                    "ok": self.client_exe_path().is_file(),
                    "status": "ok" if self.client_exe_path().is_file() else "fail",
                    "detail": "已打包，可在联机页下载"
                    if self.client_exe_path().is_file()
                    else "缺少 dist/AstroBridge.exe，请先运行构建脚本",
                }
            )

        panel_info = {
            "mode": mode,
            "platform": "windows" if os.name == "nt" else "linux",
            "bridge_needed": mode == MODE_BRIDGE,
            "domain": domain,
            "public_ipv4": public_ipv4,
            "external_ipv4": external4,
            "game_port": game_port,
            "expected_public_ip": expected_public_ip,
            "public_ip_setting": public_ip_setting,
            "join_address": (
                f"127.0.0.1:{game_port}"
                if mode == MODE_BRIDGE
                else (f"{public_ipv4}:{game_port}" if public_ipv4 else "")
            ),
            "server_url": ((status.get("rcon") or {}).get("stats") or {}).get("serverURL") or "",
            "ipv6_enabled": engine_ipv6,
            "udp_bindings": bindings,
            "ipv6_binding": ipv6_binding,
            "local_ipv6": local6,
            "recommended_ipv6": recommended_ipv6,
            "external_ipv6": external,
            "dns": records,
            "dns_matches": dns_matches,
            "checks": checks,
            "client": {
                "exe_exists": self.client_exe_path().is_file(),
                "exe_path": str(self.client_exe_path()),
                "exe_size": self.client_exe_path().stat().st_size
                if self.client_exe_path().is_file()
                else 0,
                "download_url": "/api/client/download",
                "package_url": "/api/client/package",
            },
            "ddns": {
                "provider": (state.get("ddns") or {}).get("provider", "none"),
                "zone_name": (state.get("ddns") or {}).get("zone_name", ""),
                "auto": bool((state.get("ddns") or {}).get("auto")),
                "token_set": bool((state.get("ddns") or {}).get("token")),
                "last": self._ddns_last,
            },
            "client_config": {
                "path": state.get("client_config_path", ""),
                "exists": Path(state.get("client_config_path", "")).is_file()
                if state.get("client_config_path")
                else False,
                "ipv6_enabled": self.client_ipv6_enabled(),
            },
        }
        data = {
            "ok": True,
            "checked_at": _now(),
            "server_running": status["running"],
            **panel_info,
        }
        with self._lock:
            self._cache = data
            self._cache_at = time.time()
        return data

    def invalidate(self) -> None:
        with self._lock:
            self._cache = None
            self._cache_at = 0

    # ---------------------------------------------------------------- DDNS
    def _ddns_config(self) -> dict[str, Any]:
        config = self.store.state.get("ddns") or {}
        return {
            "provider": (config.get("provider") or "none").lower(),
            "token": config.get("token") or "",
            "zone_name": config.get("zone_name") or "",
            "auto": bool(config.get("auto")),
        }

    def save_ddns(self, payload: dict[str, Any]) -> dict[str, Any]:
        provider = str(payload.get("provider") or "none").lower()
        if provider not in {"none", "duckdns", "cloudflare"}:
            raise ValueError("不支持的 DDNS 提供商")
        token = str(payload.get("token") or "").strip()
        if not token:
            existing = self.store.state.get("ddns") or {}
            token = str(existing.get("token") or "").strip()
        zone_name = str(payload.get("zone_name") or "").strip()
        auto = bool(payload.get("auto"))
        domain = str(self.store.state.get("public_domain") or "").strip()
        if provider != "none":
            if not domain:
                raise ValueError("请先填写联机域名")
            if not token:
                raise ValueError("请填写 DDNS API Token")
            if provider == "duckdns":
                sub = domain.lower().removesuffix(".duckdns.org")
                if not sub or "." in sub or not re.fullmatch(r"[a-z0-9-]{1,63}", sub):
                    raise ValueError("DuckDNS 域名格式应为 name.duckdns.org")
        self.store.state["ddns"] = {
            "provider": provider,
            "token": token,
            "zone_name": zone_name,
            "auto": auto,
        }
        self.store.save()
        self.invalidate()
        return self.snapshot(force=True)

    def _cloudflare_zone(self, token: str, domain: str, zone_name: str) -> tuple[str, str]:
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "AstroneerPanel/1.0",
        }
        candidates: list[str] = []
        if zone_name:
            candidates.append(zone_name)
        else:
            parts = domain.split(".")
            for i in range(len(parts) - 1):
                candidate = ".".join(parts[i:])
                if candidate.count(".") >= 1:
                    candidates.append(candidate)
        last_error = ""
        for candidate in candidates:
            url = "https://api.cloudflare.com/client/v4/zones?name=" + urllib.parse.quote(candidate)
            try:
                req = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(req, timeout=8) as response:
                    body = json.loads(response.read().decode("utf-8"))
                if body.get("success") and body.get("result"):
                    return str(body["result"][0]["id"]), str(body["result"][0]["name"])
                last_error = str(body.get("errors") or "zone not found")
            except (OSError, ValueError, urllib.error.URLError) as exc:
                last_error = str(exc)
        raise RuntimeError(f"无法确定 Cloudflare Zone：{last_error}")

    def _cloudflare_update(self, token: str, domain: str, zone_name: str, ip: str) -> str:
        zone_id, found_zone = self._cloudflare_zone(token, domain, zone_name)
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "AstroneerPanel/1.0",
        }
        query = urllib.parse.urlencode({"type": "AAAA", "name": domain})
        url = f"https://api.cloudflare.com/client/v4/zones/{zone_id}/dns_records?{query}"
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=8) as response:
            result = json.loads(response.read().decode("utf-8"))
        payload = {
            "type": "AAAA",
            "name": domain,
            "content": ip,
            "ttl": 1,
            "proxied": False,
            "comment": "Managed by ASTRO // CONTROL",
        }
        existing = result.get("result") if result.get("success") else None
        if existing:
            record_id = existing[0]["id"]
            req = urllib.request.Request(
                f"https://api.cloudflare.com/client/v4/zones/{zone_id}/dns_records/{record_id}",
                data=json.dumps(payload).encode("utf-8"),
                headers=headers,
                method="PUT",
            )
        else:
            req = urllib.request.Request(
                f"https://api.cloudflare.com/client/v4/zones/{zone_id}/dns_records",
                data=json.dumps(payload).encode("utf-8"),
                headers=headers,
                method="POST",
            )
        with urllib.request.urlopen(req, timeout=8) as response:
            body = json.loads(response.read().decode("utf-8"))
        if not body.get("success"):
            raise RuntimeError(f"Cloudflare 更新失败：{body.get('errors')}")
        return f"{domain} AAAA → {ip}（Zone: {found_zone}）"

    def _duckdns_update(self, token: str, domain: str, ip: str) -> str:
        sub = domain.lower().removesuffix(".duckdns.org")
        query = urllib.parse.urlencode({"domains": sub, "token": token, "ipv6": ip, "verbose": "true"})
        url = "https://www.duckdns.org/update?" + query
        req = urllib.request.Request(url, headers={"User-Agent": "AstroneerPanel/1.0"})
        with urllib.request.urlopen(req, timeout=10) as response:
            text = response.read().decode("utf-8", errors="replace").strip()
        if not text.startswith("OK"):
            raise RuntimeError(f"DuckDNS 更新失败：{text or '未知错误'}")
        return f"{domain} AAAA → {ip}"

    def sync_ddns(self, manual: bool = True) -> dict[str, Any]:
        cfg = self._ddns_config()
        if cfg["provider"] == "none":
            raise RuntimeError("尚未配置 DDNS 提供商")
        domain = str(self.store.state.get("public_domain") or "").strip()
        if not domain:
            raise RuntimeError("尚未填写联机域名")
        ip = self.preferred_ipv6(force_external=True)
        if not ip:
            raise RuntimeError("当前网络没有可用的公网 IPv6 地址")
        started = _now()
        try:
            if cfg["provider"] == "cloudflare":
                detail = self._cloudflare_update(cfg["token"], domain, cfg["zone_name"], ip)
            elif cfg["provider"] == "duckdns":
                detail = self._duckdns_update(cfg["token"], domain, ip)
            else:
                raise RuntimeError("不支持的 DDNS 提供商")
            record = {
                "time": _now(),
                "ok": True,
                "message": detail,
                "ip": ip,
                "provider": cfg["provider"],
            }
        except Exception as exc:  # surface API errors in the panel
            record = {
                "time": _now(),
                "ok": False,
                "message": str(exc),
                "ip": ip,
                "provider": cfg["provider"],
            }
        with self._lock:
            self._ddns_last = record
            self._ddns_last_ts = time.time()
        self.invalidate()
        self.manager.events.add(
            "ddns",
            f"DDNS {'成功' if record['ok'] else '失败'}：{record['message']}",
            "success" if record["ok"] else "error",
        )
        if not record["ok"]:
            raise RuntimeError(record["message"])
        return record

    def auto_sync_if_due(self) -> None:
        cfg = self._ddns_config()
        if not cfg["auto"] or cfg["provider"] == "none" or not self.store.state.get("public_domain"):
            return
        if time.time() - self._ddns_last_ts < 250:
            return
        try:
            self.sync_ddns(manual=False)
        except Exception:
            pass

    # -------------------------------------------------------------- client file
    def client_exe_path(self) -> Path:
        return self.project_dir / "dist" / CLIENT_EXE_NAME

    def client_ipv6_enabled(self) -> bool:
        path = self.store.state.get("client_config_path")
        if not path or not Path(path).is_file():
            return False
        try:
            ini = IniFile(path)
            value = ini.get("SystemSettings", "net.DisableIPv6", "")
            return str(value).strip().lower() in {"0", "false", "no", "off"}
        except OSError:
            return False

    def enable_client_ipv6(self) -> dict[str, Any]:
        path_value = self.store.state.get("client_config_path") or ""
        if not path_value:
            raise RuntimeError("无法确定本机 Astroneer 客户端配置路径")
        path = Path(path_value)
        path.parent.mkdir(parents=True, exist_ok=True)
        ini = IniFile(path)
        ini.set("SystemSettings", "net.DisableIPv6", "0")
        backup = ini.save(backup_dir=self.store.backup_dir)
        self.invalidate()
        self.manager.events.add("panel", "已为本机 Astroneer 客户端开启 IPv6", "success")
        return {"path": str(path), "backup": str(backup) if backup else None}

    # ------------------------------------------------------------ bridge build
    def public_domain(self) -> str:
        return str(self.store.state.get("public_domain") or "").strip()

    def build_client_package(self, target: Optional[Path] = None) -> Path:
        exe = self.client_exe_path()
        if not exe.is_file():
            raise RuntimeError("尚未构建 AstroBridge.exe，请先运行 build-client.bat")
        domain = self.public_domain()
        if not domain:
            raise RuntimeError("请先填写联机域名，再生成联机客户端包")
        port = self.manager.game_port() or 7777
        out_dir = self.project_dir / "dist"
        out_dir.mkdir(parents=True, exist_ok=True)
        if target is None:
            safe = re.sub(r"[^A-Za-z0-9.-]", "_", domain)
            target = out_dir / f"AstroBridge-{safe}-{port}.zip"
        config_text = (
            "; AstroBridge 配置文件\r\n"
            f"server={domain}\r\n"
            f"port={port}\r\n"
            f"local_port={port}\r\n"
            "prefer_ipv6=1\r\n"
        )
        bat = (
            "@echo off\r\n"
            "chcp 65001 >nul\r\n"
            "cd /d \"%~dp0\"\r\n"
            "start \"\" \"%~dp0AstroBridge.exe\" --autostart\r\n"
        )
        readme = (
            "AstroBridge · Astroneer IPv4 → IPv6 联机桥\r\n"
            "================================================\r\n\r\n"
            f"服务器域名：{domain}\r\n"
            f"游戏端口：{port}\r\n"
            f"本地游戏连接地址：127.0.0.1:{port}\r\n\r\n"
            "使用方法：\r\n"
            "1. 先启动 Astroneer，并停在主菜单。\r\n"
            "2. 双击“启动连接.bat”（或直接打开 AstroBridge.exe 后点击“启动桥接”）。\r\n"
            "3. 在游戏里加入服务器；游戏会连接本机 127.0.0.1 的转发端口。\r\n"
            "4. 游戏连接到服务器期间请保持 AstroBridge 窗口运行。\r\n\r\n"
            "注意：\r\n"
            "- 服务器宿主电脑不需要运行 AstroBridge，直接加入即可。\r\n"
            "- 每台玩家电脑只需运行一个 AstroBridge。\r\n"
            "- 本地端口被占用时，请先关闭本机其他占用该 UDP 端口的程序。\r\n"
        )
        with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.write(exe, "AstroBridge.exe")
            zf.writestr("AstroBridge.cfg", config_text)
            zf.writestr("启动连接.bat", bat)
            zf.writestr("使用说明.txt", readme)
        return target

    # ---------------------------------------------------------------- actions
    def update_connection(
        self,
        mode: str,
        domain: str,
        write_config: bool = True,
        public_ipv4: str = "",
    ) -> dict[str, Any]:
        mode = (mode or MODE_DIRECT).lower()
        if mode not in {MODE_BRIDGE, MODE_DIRECT}:
            raise ValueError("未知的联机模式")
        domain = (domain or "").strip()
        if domain and not validate_domain(domain) and not _is_ip(domain):
            raise ValueError("域名格式不正确")
        if mode == MODE_BRIDGE and not domain:
            raise ValueError("旧版桥接模式需要填写 IPv6 域名")
        public_ipv4 = (public_ipv4 or str(self.store.state.get("public_ipv4") or "")).strip()
        if mode == MODE_DIRECT:
            if not public_ipv4:
                public_ipv4 = self.external_ipv4(force=True) or ""
            if not public_ipv4:
                raise ValueError("无法获取服务器公网 IPv4，请手动填写 PublicIP")
            try:
                public_ipv4 = normalize_public_ipv4(public_ipv4)
            except ValueError as exc:
                raise ValueError(str(exc)) from exc
        elif public_ipv4:
            try:
                public_ipv4 = normalize_public_ipv4(public_ipv4)
            except ValueError as exc:
                raise ValueError(str(exc)) from exc
        if self.manager.is_running() and write_config:
            raise RuntimeError("修改联机地址需要停止服务器（PublicIP 在启动时读取）")
        if write_config:
            config = read_config(self.store, self.manager)
            payload = {
                "panel": {
                    **config["panel"],
                    "public_domain": domain,
                    "public_ipv4": public_ipv4,
                    "connection_mode": mode,
                },
                "astro": config["astro"],
                "engine": {
                    "port": config["engine"].get("port") or 7777,
                    "ipv6_enabled": config["engine"].get("ipv6_enabled", True),
                },
            }
            save_config(self.store, self.manager, payload)
        else:
            self.store.state["public_domain"] = domain
            self.store.state["public_ipv4"] = public_ipv4
            self.store.state["connection_mode"] = mode
            self.store.save()
        self.invalidate()
        return self.snapshot(force=True)


def _is_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value.strip("[]"))
        return True
    except ValueError:
        return False
