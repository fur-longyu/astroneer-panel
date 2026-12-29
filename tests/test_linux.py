from __future__ import annotations

import json
import os
import socket
import tempfile
import time
import unittest
from pathlib import Path

from astroneer_panel.network import udp_bindings
from astroneer_panel.procs import find_server_processes
from astroneer_panel.server import EventLog, ServerManager
from astroneer_panel.state import StateStore


@unittest.skipIf(os.name == "nt", "Linux-only process and /proc tests")
class LinuxLaunchTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="astro-linux-")
        self.root = Path(self._tmp.name)
        self.server = self.root / "AstroneerServer"
        config = self.server / "Astro/Saved/Config/WindowsServer"
        config.mkdir(parents=True)
        (self.server / "AstroServer.exe").write_bytes(b"MZfake")
        (config / "AstroServerSettings.ini").write_text(
            "[/Script/Astro.AstroServerSettings]\r\n"
            "PublicIP=8.8.8.8\r\n"
            "ServerName=LinuxTest\r\n"
            "ConsolePort=39001\r\n"
            "ConsolePassword=test-secret\r\n",
            encoding="utf-8",
        )
        (config / "Engine.ini").write_text(
            "[URL]\r\nPort=8777\r\n[SystemSettings]\r\nnet.DisableIPv6=0\r\n",
            encoding="utf-8",
        )
        self.data = self.root / "panel"
        self.data.mkdir()
        state = {
            "server_dir": str(self.server),
            "save_folder": str(self.root / "saves"),
            "server_name": "LinuxTest",
            "public_ipv4": "8.8.8.8",
            "connection_mode": "direct",
            "ddns": {"provider": "none", "auto": False},
            "client_config_path": "",
            "panel": {"host": "127.0.0.1", "port": 8765},
        }
        (self.data / "panel-state.json").write_text(json.dumps(state), encoding="utf-8")

        # Simulate Wine: make the process command line carry the Windows server
        # path, exactly as /proc does when a Wine-hosted server is running.
        self.fake_wine = self.root / "fake-wine"
        self.fake_wine.write_text(
            "#!/usr/bin/env python3\n"
            "import os, sys\n"
            "os.execv('/bin/sleep', [sys.argv[1], '60'])\n",
            encoding="utf-8",
        )
        self.fake_wine.chmod(0o755)
        self._old_wine = os.environ.get("ASTRO_WINE")
        os.environ["ASTRO_WINE"] = str(self.fake_wine)

        self.store = StateStore(self.data)
        self.manager = ServerManager(self.store, EventLog())

    def tearDown(self) -> None:
        try:
            if self.manager.is_running():
                self.manager.stop(save=False, force=True)
        finally:
            self.manager.shutdown()
            if self._old_wine is None:
                os.environ.pop("ASTRO_WINE", None)
            else:
                os.environ["ASTRO_WINE"] = self._old_wine
            self._tmp.cleanup()

    def test_linux_wine_launch_and_proc_detection(self) -> None:
        started = self.manager.start()
        self.assertTrue(self.manager.is_running())
        self.assertTrue(started["running"])
        pids = self.manager.running_pids()
        self.assertTrue(pids)
        # Poll: the fake process can take a moment to appear in /proc.
        procs = []
        for _ in range(30):
            procs = find_server_processes(self.store.server_dir)
            if procs:
                break
            time.sleep(0.05)
        self.assertTrue(procs, "fake Wine server was not found via /proc")
        self.assertTrue(any(proc["name"] == "AstroServer.exe" for proc in procs))
        stopped = self.manager.stop(save=False, force=True)
        self.assertFalse(stopped["running"])
        self.assertFalse(self.manager.is_running())

    def test_udp6_socket_is_reported_from_proc(self) -> None:
        sock = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
        try:
            try:
                sock.bind(("::", 0))
            except OSError as exc:
                self.skipTest(f"IPv6 loopback is unavailable: {exc}")
            port = sock.getsockname()[1]
            bindings = udp_bindings(port)
            self.assertTrue(
                any(binding["address"] == "::" and binding["port"] == port for binding in bindings),
                f"no IPv6 wildcard binding found in {bindings}",
            )
        finally:
            sock.close()


@unittest.skipIf(os.name == "nt", "Linux-only path migration tests")
class LinuxStateTests(unittest.TestCase):
    def test_windows_paths_are_migrated_to_linux_defaults(self) -> None:
        with tempfile.TemporaryDirectory(prefix="astro-state-") as tmp:
            root = Path(tmp)
            server = root / "AstroneerServer"
            server.mkdir()
            (server / "AstroServer.exe").write_bytes(b"fake")
            data = root / "panel"
            data.mkdir()
            (data / "panel-state.json").write_text(
                json.dumps(
                    {
                        "server_dir": str(server),
                        "save_folder": r"D:\Astors\servers\save",
                        "connection_mode": "bridge",
                        "public_domain": "play.example.com",
                    }
                ),
                encoding="utf-8",
            )
            store = StateStore(data)
            self.assertEqual(store.state["connection_mode"], "direct")
            self.assertEqual(
                Path(store.state["save_folder"]),
                server / "Astro" / "Saved" / "SaveGames",
            )


if __name__ == "__main__":
    unittest.main()
