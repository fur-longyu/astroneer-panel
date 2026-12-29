"""End-to-end smoke test for AstroBridge's UDP IPv4 -> IPv6 relay.

Requires Windows and the built dist/AstroBridge.exe.  It starts a local IPv6
UDP echo server, launches the bridge with --autostart, sends three datagrams
from IPv4 loopback, and verifies they come back unchanged.
"""

from __future__ import annotations

import socket
import subprocess
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXE = ROOT / "dist" / "AstroBridge.exe"
REMOTE_PORT = 18778
LOCAL_PORT = 18777


def main() -> int:
    if not EXE.is_file():
        print("missing dist/AstroBridge.exe; run tools/build-client.bat first")
        return 2
    running = True
    seen: list[tuple] = []

    def echo_server() -> None:
        server = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
        server.bind(("::1", REMOTE_PORT))
        server.settimeout(0.5)
        try:
            while running:
                try:
                    data, address = server.recvfrom(65535)
                except socket.timeout:
                    continue
                seen.append(address)
                server.sendto(b"ECHO:" + data, address)
        finally:
            server.close()

    thread = threading.Thread(target=echo_server, daemon=True)
    thread.start()
    bridge = subprocess.Popen(
        [
            str(EXE),
            "--server",
            "::1",
            "--port",
            str(REMOTE_PORT),
            "--local-port",
            str(LOCAL_PORT),
            "--autostart",
        ]
    )
    ok = True
    try:
        time.sleep(3)
        client = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        client.settimeout(3)
        for index in range(3):
            client.sendto(f"ping-{index}".encode(), ("127.0.0.1", LOCAL_PORT))
            data, address = client.recvfrom(65535)
            expected = f"ECHO:ping-{index}".encode()
            if data != expected or address != ("127.0.0.1", LOCAL_PORT):
                print(f"unexpected response: {data!r} from {address}")
                ok = False
        client.close()
        print(f"IPv6 echo server saw {len(seen)} datagram(s)")
    except Exception as exc:
        print(f"relay test failed: {exc}")
        ok = False
    finally:
        bridge.terminate()
        try:
            bridge.wait(timeout=4)
        except subprocess.TimeoutExpired:
            bridge.kill()
        running = False
        thread.join(timeout=3)
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
