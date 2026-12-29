from __future__ import annotations

import json
import shutil
import socket
import threading
import time
import unittest
import uuid
import urllib.error
import urllib.request
from pathlib import Path

from astroneer_panel.config_service import public_ip_for_mode, save_config, read_config
from astroneer_panel.ini import IniFile
from astroneer_panel.network import select_preferred_ipv6
from astroneer_panel.rcon import RconClient, RconError, RconSession
from astroneer_panel.server import EventLog, ServerManager
from astroneer_panel.state import (
    SETTINGS_SECTION,
    StateStore,
    parse_run_script,
    settings_section,
)
from astroneer_panel.web import PanelContext, PanelHTTPServer, PanelHandler

TEST_TMP = Path(__file__).resolve().parent / ".tmp"


class make_tmp:
    """Create a writable scratch directory under the project.

    The DSH sandbox does not allow writing inside directories produced by
    tempfile.mkdtemp(), but ordinary directories under the workspace work.
    """

    def __init__(self) -> None:
        self.path = None

    def __enter__(self) -> str:
        TEST_TMP.mkdir(parents=True, exist_ok=True)
        self.path = TEST_TMP / ("case-" + uuid.uuid4().hex[:10])
        self.path.mkdir(parents=True, exist_ok=True)
        return str(self.path)

    def __exit__(self, exc_type, exc, tb) -> None:
        if self.path is not None:
            shutil.rmtree(self.path, ignore_errors=True)


class IniTests(unittest.TestCase):
    def test_preserves_comments_and_uses_canonical_section(self) -> None:
        with make_tmp() as tmp:
            path = Path(tmp) / "Engine.ini"
            path.write_text(
                "; keep me\r\n[Core.System]\r\nPaths=../../Engine\r\n\r\n[URL]\r\nPort=7777\r\n",
                encoding="utf-8",
            )
            ini = IniFile(path)
            ini.set("URL", "Port", "8777")
            ini.set("SystemSettings", "net.DisableIPv6", "0")
            text = ini.to_text()
            self.assertIn("; keep me", text)
            self.assertIn("Port=8777", text)
            self.assertIn("net.DisableIPv6=0", text)
            self.assertIn("[SystemSettings]", text)

    def test_settings_section_prefers_the_class_section(self) -> None:
        ini = IniFile(text="[AstroServerSettings]\r\nServerName=legacy\r\n")
        self.assertEqual(settings_section(ini), "AstroServerSettings")
        ini.set(SETTINGS_SECTION, "ServerName", "new")
        self.assertEqual(settings_section(ini), SETTINGS_SECTION)
        self.assertEqual(ini.get(SETTINGS_SECTION, "ServerName"), "new")

    def test_run_script_parser(self) -> None:
        with make_tmp() as tmp:
            server = Path(tmp)
            (server / "runservers.bat").write_text(
                '@echo off\r\nAstroServer.exe -log -SAVEFOLDER "D:\\Astors\\servers\\save" -SERVERNAME "xyang"\r\n',
                encoding="utf-8",
            )
            parsed = parse_run_script(server)
            self.assertEqual(parsed["save_folder"], r"D:\Astors\servers\save")
            self.assertEqual(parsed["server_name"], "xyang")


class Ipv6SelectionTests(unittest.TestCase):
    def test_prefers_stable_address_on_the_same_interface(self) -> None:
        entries = [
            {"address": "2409:aaaa:1::10", "interface": "WLAN", "temporary": False},
            {"address": "2409:aaaa:1::20", "interface": "Ethernet", "temporary": True},
            {"address": "2409:aaaa:1::21", "interface": "Ethernet", "temporary": False},
            {"address": "2409:aaaa:1::22", "interface": "Ethernet", "temporary": True},
        ]
        # The internet sees the temporary Ethernet address.  The stable
        # address on that same interface is the right AAAA target, rather
        # than the stable WLAN address.
        self.assertEqual(
            select_preferred_ipv6(entries, "2409:aaaa:1::22"),
            "2409:aaaa:1::21",
        )
        self.assertEqual(select_preferred_ipv6(entries, "2001:db8::99"), "2001:db8::99")
        self.assertEqual(select_preferred_ipv6(entries, None), "2409:aaaa:1::10")


class FakeRconServer:
    def __init__(self, responses: dict[str, bytes]):
        self.responses = responses
        self.received: list[bytes] = []
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.port = self.sock.getsockname()[1]
        self.running = True
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self) -> None:
        while self.running:
            try:
                conn, _addr = self.sock.accept()
            except OSError:
                break
            with conn:
                conn.settimeout(1)
                data = b""
                try:
                    while b"\n" not in data:
                        chunk = conn.recv(4096)
                        if not chunk:
                            break
                        data += chunk
                except OSError:
                    pass
                self.received.append(data)
                # One packet carries password + command; the fake server
                # answers based on the last line.
                lines = [line for line in data.splitlines() if line]
                command = lines[-1].decode("utf-8", errors="replace") if lines else ""
                response = self.responses.get(command)
                if response:
                    conn.sendall(response)

    def close(self) -> None:
        self.running = False
        try:
            self.sock.close()
        except OSError:
            pass


class PersistentRconServer:
    def __init__(self, responses: dict[str, bytes], password: str = "pw"):
        self.responses = responses
        self.password = password
        self.received: list[str] = []
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.port = self.sock.getsockname()[1]
        self.running = True
        self.thread = threading.Thread(target=self._accept, daemon=True)
        self.thread.start()

    def _accept(self) -> None:
        while self.running:
            try:
                conn, _addr = self.sock.accept()
            except OSError:
                break
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn: socket.socket) -> None:
        buffer = b""
        authed = False
        with conn:
            conn.settimeout(1)
            while self.running:
                try:
                    chunk = conn.recv(4096)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if not chunk:
                    break
                buffer += chunk
                while b"\n" in buffer:
                    line, _sep, buffer = buffer.partition(b"\n")
                    text = line.rstrip(b"\r").decode("utf-8", errors="replace")
                    if not authed:
                        if text == self.password:
                            authed = True
                            continue
                        if not self.password:
                            authed = True
                        else:
                            continue
                    self.received.append(text)
                    response = self.responses.get(text)
                    if response is not None:
                        conn.sendall(response)

    def close(self) -> None:
        self.running = False
        try:
            self.sock.close()
        except OSError:
            pass


class RconSessionTests(unittest.TestCase):
    def test_persistent_session_uses_one_connection(self) -> None:
        fake = PersistentRconServer(
            {
                "DSServerStatistics": b'{"build":"1.47","playersInGame":0}\r\n\r\n',
                "DSListPlayers": b'{"playerInfo":[]}\r\n',
            }
        )
        try:
            session = RconSession("127.0.0.1", fake.port, "pw", timeout=2)
            first = session.command("ServerStatistics")
            self.assertEqual(first.data["build"], "1.47")
            second = session.command("ListPlayers")
            self.assertEqual(second.data, {"playerInfo": []})
            # The extra blank line from the first response must not be read as
            # the response to the second command.
            self.assertEqual(fake.received, ["DSServerStatistics", "DSListPlayers"])
            session.close()
        finally:
            fake.close()

    def test_silent_sequence_can_keep_the_connection_open(self) -> None:
        fake = PersistentRconServer({})
        try:
            session = RconSession("127.0.0.1", fake.port, "pw", timeout=2)
            session.command("SaveGame", expect_response=False, close_after=False)
            session.command("ServerShutdown", expect_response=False)
            deadline = time.time() + 2
            while time.time() < deadline and len(fake.received) < 2:
                time.sleep(0.01)
            self.assertEqual(fake.received, ["DSSaveGame", "DSServerShutdown"])
        finally:
            fake.close()


class RconTests(unittest.TestCase):
    def test_command_adds_ds_prefix_and_parses_json(self) -> None:
        fake = FakeRconServer({"DSListPlayers": b'{"playerInfo":[]}\r\n'})
        try:
            client = RconClient("127.0.0.1", fake.port, "secret", timeout=2)
            result = client.command("ListPlayers")
            self.assertTrue(result.ok)
            self.assertEqual(result.data, {"playerInfo": []})
            self.assertEqual(result.raw, '{"playerInfo":[]}')
            self.assertIn(b"secret", fake.received[0])
            self.assertIn(b"DSListPlayers", fake.received[0])
        finally:
            fake.close()

    def test_silent_command_does_not_fail_when_server_does_not_reply(self) -> None:
        fake = FakeRconServer({})
        try:
            client = RconClient("127.0.0.1", fake.port, "", timeout=1)
            result = client.command_silent("SaveGame", wait=0.2)
            self.assertTrue(result.no_response)
            self.assertTrue(result.ok)
        finally:
            fake.close()

    def test_connection_refused(self) -> None:
        # Find a free port and immediately release it.
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        client = RconClient("127.0.0.1", port, "", timeout=0.5)
        with self.assertRaises(RconError):
            client.command("ListPlayers")


class FakeManager:
    """Enough of ServerManager for config persistence tests."""

    def __init__(self, astro: IniFile, engine: IniFile):
        self.astro = astro
        self.engine = engine
        self.running = False

    def is_running(self):
        return self.running

    def read_astro_settings(self):
        return self.astro

    def read_engine(self):
        return self.engine

    def game_port(self):
        try:
            return int(self.engine.get("URL", "Port", "8777"))
        except ValueError:
            return 8777

    def ipv6_enabled(self):
        return self.engine.get("SystemSettings", "net.DisableIPv6", "") == "0"

    def rcon_config(self):
        section = settings_section(self.astro)
        port = self.astro.get(section, "ConsolePort", "0") or "0"
        return {"port": int(port), "password": self.astro.get(section, "ConsolePassword", "") or "", "enabled": True}

    def force_refresh(self):
        pass


class ConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = make_tmp()
        self.root = Path(self.tmp.__enter__())
        self.server = self.root / "ASTRONEER Dedicated Server"
        (self.server / "Astro" / "Saved" / "Config" / "WindowsServer").mkdir(parents=True)
        (self.server / "AstroServer.exe").write_bytes(b"fake")
        self.settings_path = self.server / "Astro" / "Saved" / "Config" / "WindowsServer" / "AstroServerSettings.ini"
        self.engine_path = self.server / "Astro" / "Saved" / "Config" / "WindowsServer" / "Engine.ini"
        self.settings_path.write_text(
            "[/Script/Astro.AstroServerSettings]\r\n"
            "ConsolePassword=\r\n"
            "PublicIP=\r\n"
            "ServerName=\r\n"
            "OwnerName=\r\n",
            encoding="utf-8",
        )
        self.engine_path.write_text(
            "[Core.System]\r\nPaths=../../Engine\r\n\r\n[URL]\r\nPort=7777\r\n",
            encoding="utf-8",
        )
        self.data = self.root / "panel"
        self.data.mkdir()
        state = {
            "server_dir": str(self.server),
            "save_folder": str(self.root / "saves"),
            "server_name": "PanelTest",
            "public_domain": "play.example.com",
            "connection_mode": "bridge",
            "ddns": {"provider": "none", "token": "", "zone_name": "", "auto": False},
            "client_config_path": "",
            "panel": {"host": "127.0.0.1", "port": 8765},
        }
        (self.data / "panel-state.json").write_text(json.dumps(state), encoding="utf-8")
        self.store = StateStore(self.data)

    def tearDown(self) -> None:
        self.tmp.__exit__(None, None, None)

    def test_save_config_writes_canonical_section_and_bridge_public_ip(self) -> None:
        astro = IniFile(self.settings_path)
        engine = IniFile(self.engine_path)
        manager = FakeManager(astro, engine)
        save_config(
            self.store,
            manager,
            {
                "panel": {
                    "server_dir": str(self.server),
                    "save_folder": str(self.root / "saves"),
                    "server_name": "PanelTest",
                    "public_domain": "play.example.com",
                    "connection_mode": "bridge",
                },
                "astro": {
                    "ConsolePort": "39001",
                    "ConsolePassword": "very-secret",
                    "MaximumPlayerCount": "6",
                    "bLoadAutoSave": "True",
                },
                "engine": {"port": 8777, "ipv6_enabled": True},
            },
        )
        written = IniFile(self.settings_path)
        self.assertTrue(written.has_section(SETTINGS_SECTION))
        self.assertEqual(written.get(SETTINGS_SECTION, "PublicIP"), "127.0.0.1")
        self.assertEqual(written.get(SETTINGS_SECTION, "ConsolePort"), "39001")
        self.assertEqual(written.get(SETTINGS_SECTION, "ConsolePassword"), "very-secret")
        self.assertEqual(written.get(SETTINGS_SECTION, "ServerName"), "PanelTest")
        self.assertEqual(written.get(SETTINGS_SECTION, "MaximumPlayerCount"), "6")
        engine_out = self.engine_path.read_text(encoding="utf-8")
        self.assertIn("Port=8777", engine_out)
        self.assertIn("net.DisableIPv6=0", engine_out)
        self.assertEqual(self.store.state["public_domain"], "play.example.com")
        self.assertEqual(
            Path(self.store.state["save_folder"]),
            self.server / "Astro" / "Saved" / "SaveGames",
        )

    def test_save_config_direct_native_uses_public_ipv4_without_domain(self) -> None:
        # direct is Astroneer's native IPv6 mode: PublicIP stays a public IPv4
        # and the domain is optional.  An explicitly empty domain clears the
        # previous value (the UI sends "" when the optional field is empty).
        astro = IniFile(self.settings_path)
        engine = IniFile(self.engine_path)
        manager = FakeManager(astro, engine)
        save_config(
            self.store,
            manager,
            {
                "panel": {
                    "server_dir": str(self.server),
                    "save_folder": str(self.root / "saves"),
                    "server_name": "NativeTest",
                    "public_domain": "",
                    "public_ipv4": "8.8.8.8",
                    "connection_mode": "direct",
                },
                "astro": {"ConsolePort": "39001", "ConsolePassword": "secret"},
                "engine": {"port": 8777, "ipv6_enabled": True},
            },
        )
        written = IniFile(self.settings_path)
        self.assertEqual(written.get(SETTINGS_SECTION, "PublicIP"), "8.8.8.8")
        self.assertEqual(self.store.state["public_ipv4"], "8.8.8.8")
        self.assertEqual(self.store.state["public_domain"], "")
        self.assertEqual(self.store.state["connection_mode"], "direct")

    def test_direct_mode_rejects_loopback_public_ip(self) -> None:
        astro = IniFile(self.settings_path)
        engine = IniFile(self.engine_path)
        manager = FakeManager(astro, engine)
        with self.assertRaisesRegex(Exception, "公网 IPv4"):
            save_config(
                self.store,
                manager,
                {
                    "panel": {
                        "server_dir": str(self.server),
                        "save_folder": str(self.root / "saves"),
                        "server_name": "NativeTest",
                        "public_domain": "",
                        "public_ipv4": "127.0.0.1",
                        "connection_mode": "direct",
                    },
                    "astro": {},
                    "engine": {"port": 8777, "ipv6_enabled": True},
                },
            )

    def test_public_ip_for_mode_signature(self) -> None:
        self.assertEqual(public_ip_for_mode("direct", "", "8.8.8.8"), "8.8.8.8")
        self.assertEqual(public_ip_for_mode("bridge", "play.example.com"), "127.0.0.1")


class HttpAuthTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = make_tmp()
        self.root = Path(self.tmp.__enter__())
        server = self.root / "srv"
        (server / "Astro" / "Saved" / "Config" / "WindowsServer").mkdir(parents=True)
        (server / "AstroServer.exe").write_bytes(b"fake")
        (server / "Astro" / "Saved" / "Config" / "WindowsServer" / "AstroServerSettings.ini").write_text(
            "[/Script/Astro.AstroServerSettings]\r\n", encoding="utf-8"
        )
        (server / "Astro" / "Saved" / "Config" / "WindowsServer" / "Engine.ini").write_text(
            "[URL]\r\nPort=8777\r\n", encoding="utf-8"
        )
        data = self.root / "data"
        data.mkdir()
        state = {
            "server_dir": str(server),
            "save_folder": str(self.root / "saves"),
            "server_name": "AuthTest",
            "public_domain": "",
            "connection_mode": "bridge",
            "ddns": {"provider": "none", "token": "", "zone_name": "", "auto": False},
            "client_config_path": "",
            "panel": {"host": "127.0.0.1", "port": 8765},
        }
        (data / "panel-state.json").write_text(json.dumps(state), encoding="utf-8")
        self.context = PanelContext(data, Path(__file__).resolve().parent.parent, password="secret")
        self.httpd = PanelHTTPServer(("127.0.0.1", 0), PanelHandler, self.context)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.port}"

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.context.close()
        self.tmp.__exit__(None, None, None)

    def test_unauthorized_then_login_and_status(self) -> None:
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(self.base + "/api/status", timeout=5)
        self.assertEqual(ctx.exception.code, 401)

        body = json.dumps({"password": "wrong"}).encode()
        req = urllib.request.Request(
            self.base + "/api/login", data=body, headers={"Content-Type": "application/json"}, method="POST"
        )
        with self.assertRaises(urllib.error.HTTPError):
            urllib.request.urlopen(req, timeout=5)

        body = json.dumps({"password": "secret"}).encode()
        req = urllib.request.Request(
            self.base + "/api/login", data=body, headers={"Content-Type": "application/json"}, method="POST"
        )
        with urllib.request.urlopen(req, timeout=5) as response:
            self.assertEqual(response.status, 200)
            cookie = response.headers.get("Set-Cookie", "").split(";", 1)[0]
            self.assertTrue(cookie.startswith("astro_session="))

        request = urllib.request.Request(self.base + "/api/status", headers={"Cookie": cookie})
        with urllib.request.urlopen(request, timeout=5) as response:
            payload = json.loads(response.read())
        self.assertEqual(response.status, 200)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["server"]["running"] is False)


if __name__ == "__main__":
    unittest.main()
