#!/usr/bin/env python3
"""Experimental Astroneer loopback-to-IPv6 UDP bridge.

Prototype for the client-side NAT-loopback layout:

    game client -> (server public IPv4 alias, local PC) -> this bridge -> server IPv6

The PC running this script must have the server's public IPv4 assigned to a
loopback interface first.  This script only forwards UDP; it does not set up
the loopback alias and it does not replace the game's server browser.

This is deliberately a small standard-library prototype so the loopback idea
can be tested without rebuilding the WinForms client.
"""

from __future__ import annotations

import argparse
import ipaddress
import socket
import sys
import threading
from typing import Dict, Optional, Tuple


ClientKey = Tuple[str, int]


class Session:
    def __init__(self, upstream: socket.socket, client: ClientKey):
        self.upstream = upstream
        self.client = client
        self.active = True


def resolve_ipv6(host: str, port: int) -> socket.socket:
    target = host.strip().strip("[]")
    try:
        infos = socket.getaddrinfo(target, port, socket.AF_INET6, socket.SOCK_DGRAM)
    except socket.gaierror as exc:
        raise SystemExit(f"无法解析 IPv6 上游 {host}:{port}：{exc}") from exc
    if not infos:
        raise SystemExit(f"{host} 没有 IPv6 地址")
    # Prefer a global/unicast address over link-local or loopback.
    infos.sort(key=lambda item: (item[4][0].startswith("fe80:"), item[4][0].startswith("::1")))
    return infos[0]


def reader_loop(session: Session, listener: socket.socket, sessions: Dict[ClientKey, Session], lock: threading.Lock) -> None:
    upstream = session.upstream
    try:
        while session.active:
            try:
                data = upstream.recv(65535)
            except socket.timeout:
                continue
            except OSError:
                break
            if not data:
                continue
            try:
                listener.sendto(data, session.client)
            except OSError:
                break
    finally:
        session.active = False
        try:
            upstream.close()
        except OSError:
            pass
        with lock:
            if sessions.get(session.client) is session:
                sessions.pop(session.client, None)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Astroneer loopback IPv4 -> server IPv6 UDP bridge")
    parser.add_argument("--local-ip", required=True, help="服务器公网 IPv4；本机必须先把它加到回环接口")
    parser.add_argument("--local-port", type=int, default=8777, help="本地监听端口（必须等于服务器端口）")
    parser.add_argument("--server", required=True, help="服务器 IPv6 地址/域名（例如 book.wafrk.top）")
    parser.add_argument("--server-port", type=int, default=8777, help="服务器游戏端口")
    args = parser.parse_args(argv)

    local_ip = args.local_ip.strip()
    try:
        parsed_local = ipaddress.IPv4Address(local_ip)
    except ValueError as exc:
        raise SystemExit("--local-ip 必须是 IPv4 地址") from exc
    if not parsed_local.is_global:
        # The server itself may accept a public-looking alias, but the game
        # client normally targets the server's registered PublicIP.  Allow
        # loopback only for an explicit local test.
        print(f"提示：{local_ip} 不是公网 IPv4；只适合本机测试。", flush=True)

    if not (1 <= args.local_port <= 65535 and 1 <= args.server_port <= 65535):
        raise SystemExit("端口必须在 1-65535")

    upstream_info = resolve_ipv6(args.server, args.server_port)
    upstream_addr = upstream_info[4]
    print(f"本地监听 {local_ip}:{args.local_port}", flush=True)
    print(f"上游 IPv6 {args.server} -> {upstream_addr}", flush=True)

    listener = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        listener.bind((local_ip, args.local_port))
    except OSError as exc:
        raise SystemExit(
            f"无法绑定 {local_ip}:{args.local_port}：{exc}\n"
            "请先以管理员身份把这个服务器公网 IPv4 加到回环接口：\n"
            f"  New-NetIPAddress -InterfaceAlias 'Loopback Pseudo-Interface 1' "
            f"-IPAddress {local_ip} -PrefixLength 32 -SkipAsSource $false"
        ) from exc

    sessions: Dict[ClientKey, Session] = {}
    lock = threading.Lock()
    print("桥接运行中；按 Ctrl+C 停止。", flush=True)
    try:
        while True:
            try:
                data, client = listener.recvfrom(65535)
            except OSError:
                break
            key = (str(client[0]), int(client[1]))
            with lock:
                session = sessions.get(key)
                if session is None:
                    upstream = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
                    try:
                        upstream.bind(("::", 0))
                        upstream.connect(upstream_addr)
                        upstream.settimeout(1.0)
                    except OSError:
                        upstream.close()
                        continue
                    session = Session(upstream, key)
                    sessions[key] = session
                    thread = threading.Thread(
                        target=reader_loop,
                        args=(session, listener, sessions, lock),
                        name=f"upstream-{key[0]}:{key[1]}",
                        daemon=True,
                    )
                    thread.start()
                    print(f"新会话 {key[0]}:{key[1]}", flush=True)
            try:
                session.upstream.send(data)
            except OSError:
                with lock:
                    if sessions.get(key) is session:
                        sessions.pop(key, None)
                session.active = False
                try:
                    session.upstream.close()
                except OSError:
                    pass
    except KeyboardInterrupt:
        print("\n停止中……", flush=True)
    finally:
        listener.close()
        with lock:
            for session in list(sessions.values()):
                session.active = False
                try:
                    session.upstream.close()
                except OSError:
                    pass
            sessions.clear()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
