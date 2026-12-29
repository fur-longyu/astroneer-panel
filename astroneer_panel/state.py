"""Panel settings and Astroneer installation discovery."""

from __future__ import annotations

import copy
import json
import os
import re
from pathlib import Path
from typing import Any, Optional

from .ini import IniFile
from .netinfo import is_public_ipv4

SERVER_EXE = "AstroServer.exe"
SETTINGS_REL = Path("Astro/Saved/Config/WindowsServer/AstroServerSettings.ini")
ENGINE_REL = Path("Astro/Saved/Config/WindowsServer/Engine.ini")
DEFAULT_SAVES_REL = Path("Astro/Saved/SaveGames")
# Unreal's fallback when Engine.ini has no [URL] Port.  The official guide
# recommends explicitly setting 8777, but an unmodified server listens here.
DEFAULT_GAME_PORT = 7777
# Unreal writes the class-qualified section name.  Keep the short name as a
# fallback for configs edited by hand or by older tools, but always write to
# the canonical section so the server actually picks the values up.
SETTINGS_SECTION = "/Script/Astro.AstroServerSettings"
SETTINGS_SECTION_SHORT = "AstroServerSettings"


def settings_section(ini: IniFile) -> str:
    if ini.has_section(SETTINGS_SECTION):
        return SETTINGS_SECTION
    if ini.has_section(SETTINGS_SECTION_SHORT):
        return SETTINGS_SECTION_SHORT
    return SETTINGS_SECTION

DEFAULT_STATE: dict[str, Any] = {
    "version": 1,
    "server_dir": "",
    "save_folder": "",
    "server_name": "Astroneer",
    "public_domain": "",
    "public_ipv4": "",
    # direct: the server registers its public IPv4 and enables IPv6.  Modern
    # Astroneer clients can use the server's IPv6 endpoint natively.
    #
    # bridge: legacy 127.0.0.1 + AstroBridge layout.  It is no longer
    # recommended because Astroneer's server shuts itself down when PublicIP is
    # loopback.  Existing bridge states are migrated to direct below.
    "connection_mode": "direct",
    "auto_sync_public_ip": True,
    "ddns": {
        "provider": "none",
        "token": "",
        "zone_name": "",
        "auto": False,
    },
    "client_config_path": "",
    "panel": {
        "host": "127.0.0.1",
        "port": 8765,
    },
}


def _default_candidates() -> list[Path]:
    env = os.environ.get("ASTRONEER_SERVER_DIR") or os.environ.get("ASTRO_SERVER_DIR")
    candidates: list[Path] = []
    if env:
        candidates.append(Path(env).expanduser())
    if os.name == "nt":
        # The machine this panel was originally built for.
        candidates.extend(
            [
                Path(r"E:\SteamLibrary\steamapps\common\ASTRONEER Dedicated Server"),
                Path(r"D:\SteamLibrary\steamapps\common\ASTRONEER Dedicated Server"),
                Path(r"C:\Program Files (x86)\Steam\steamapps\common\ASTRONEER Dedicated Server"),
                Path(r"C:\Program Files\Steam\steamapps\common\ASTRONEER Dedicated Server"),
                Path(r"D:\SteamLibrary\steamapps\common\ASTRONEER Dedicated Server"),
                Path(r"E:\Steam\steamapps\common\ASTRONEER Dedicated Server"),
            ]
        )
    else:
        home = Path.home()
        candidates.extend(
            [
                home / ".steam/steam/steamapps/common/ASTRONEER Dedicated Server",
                home / ".local/share/Steam/steamapps/common/ASTRONEER Dedicated Server",
                home / ".var/app/com.valvesoftware.Steam/.local/share/Steam/steamapps/common/ASTRONEER Dedicated Server",
                home / "AstroneerServer",
                home / "astroneer-dedicated-server",
                Path("/opt/astroneer/AstroneerServer"),
                Path("/opt/AstroneerServer"),
                Path("/opt/astroneer-dedicated-server"),
                Path("/srv/astroneer-server"),
            ]
        )
    # steamapps/common/... relative to this panel or a sibling directory.
    root = Path(__file__).resolve().parent.parent
    for base in (root, root.parent):
        candidates.append(base / "ASTRONEER Dedicated Server")
        candidates.append(base / "astroneer-dedicated-server")
    return candidates


def _linux_client_config() -> str:
    home = Path.home()
    candidates = [
        home / ".steam/steam/steamapps/compatdata/361420/pfx/drive_c/users/steamuser/AppData/Local/Astro/Saved/Config/WindowsNoEditor/Engine.ini",
        home / ".local/share/Steam/steamapps/compatdata/361420/pfx/drive_c/users/steamuser/AppData/Local/Astro/Saved/Config/WindowsNoEditor/Engine.ini",
        home / ".var/app/com.valvesoftware.Steam/.local/share/Steam/steamapps/compatdata/361420/pfx/drive_c/users/steamuser/AppData/Local/Astro/Saved/Config/WindowsNoEditor/Engine.ini",
    ]
    for path in candidates:
        if path.is_file():
            return str(path)
    return ""


def parse_run_script(server_dir: Path) -> dict[str, str]:
    """Pull -SAVEFOLDER and -SERVERNAME out of runservers.bat/.sh when present."""
    result: dict[str, str] = {}
    scripts = (
        [server_dir / "runservers.bat", server_dir / "runservers.sh"]
        if os.name == "nt"
        else [server_dir / "runservers.sh", server_dir / "runservers.bat"]
    )
    for script in scripts:
        if not script.is_file():
            continue
        try:
            text = script.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for flag, key in (("SAVEFOLDER", "save_folder"), ("SERVERNAME", "server_name")):
            match = re.search(
                rf"-{flag}\s+(?:\"([^\"]+)\"|'([^']+)'|(\S+))",
                text,
                flags=re.IGNORECASE,
            )
            if match:
                value = next((g for g in match.groups() if g is not None), "")
                if value and key not in result:
                    result[key] = value
        if result:
            break
    return result


def _public_ipv4_from_settings(server: Optional[Path]) -> str:
    if server is None:
        return ""
    try:
        ini = IniFile(server / SETTINGS_REL)
        value = ini.get(settings_section(ini), "PublicIP", "") or ""
    except OSError:
        return ""
    return value.strip() if is_public_ipv4(value) else ""


def find_server() -> Optional[Path]:
    for candidate in _default_candidates():
        try:
            if (candidate / SERVER_EXE).is_file():
                return candidate.resolve()
        except OSError:
            continue
    return None


def default_state(server_dir: Optional[Path] = None) -> dict[str, Any]:
    state = copy.deepcopy(DEFAULT_STATE)
    server = server_dir or find_server()
    if server is not None:
        state["server_dir"] = str(server)
        parsed = parse_run_script(server)
        state["server_name"] = parsed.get("server_name") or server.name
        # The 1.47 server ignores -SAVEFOLDER and always writes here.  Use the
        # real directory so uploads and backups match the server on every OS.
        state["save_folder"] = str(server / DEFAULT_SAVES_REL)
        # Adopt the address the server is already advertising.
        public_ip = _public_ipv4_from_settings(server)
        if public_ip:
            state["public_ipv4"] = public_ip
        else:
            try:
                ini = IniFile(server / SETTINGS_REL)
                legacy_public = ini.get(settings_section(ini), "PublicIP", "") or ""
                if legacy_public and re.search(r"[A-Za-z]", legacy_public):
                    state["public_domain"] = legacy_public
            except OSError:
                pass
    if os.name == "nt":
        local = os.environ.get("LOCALAPPDATA")
        if local:
            state["client_config_path"] = str(
                Path(local) / "Astro/Saved/Config/WindowsNoEditor/Engine.ini"
            )
    else:
        state["client_config_path"] = _linux_client_config()
    return state


def _deep_merge(defaults: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(defaults)
    for key, value in incoming.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


class StateStore:
    def __init__(self, data_dir: Path, explicit_state_path: Optional[Path] = None):
        self.data_dir = Path(data_dir)
        self.path = explicit_state_path or (self.data_dir / "panel-state.json")
        self.backup_dir = self.data_dir / "backups"
        self.state: dict[str, Any] = {}
        self.first_run = False
        self.load()

    def load(self) -> None:
        if self.path.exists():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if not isinstance(raw, dict):
                    raw = {}
                self.state = _deep_merge(DEFAULT_STATE, raw)
            except (OSError, ValueError):
                self.state = copy.deepcopy(DEFAULT_STATE)
        else:
            self.first_run = True
            self.state = default_state()
            self.save()
        # Fill required nested keys, and detect a server if the user has not
        # pointed the panel at one yet (or copied a Windows state file to a
        # Linux host).
        self.state = _deep_merge(DEFAULT_STATE, self.state)
        if self.state.get("connection_mode") != "direct":
            # The old bridge layout used PublicIP=127.0.0.1 and made
            # Astroneer's dedicated server exit shortly after startup.  Current
            # clients use native IPv6 through Astroneer's server listing.
            self.state["connection_mode"] = "direct"

        server = self.server_dir
        if server is None or not (server / SERVER_EXE).is_file():
            found = find_server()
            if found is not None:
                detected = default_state(found)
                for key in ("server_dir", "public_ipv4", "client_config_path"):
                    if not self.state.get(key):
                        self.state[key] = detected.get(key, "")
                if not self.state.get("server_name"):
                    self.state["server_name"] = detected.get("server_name", "")
                if not self.state.get("public_domain"):
                    self.state["public_domain"] = detected.get("public_domain", "")
                if not self.state.get("save_folder"):
                    self.state["save_folder"] = detected.get("save_folder", "")
                server = found

        if server is not None:
            # This is where the official server actually writes.  Do not let a
            # stale/custom -SAVEFOLDER path or a Windows path copied in the
            # state file break the save browser.
            self.state["save_folder"] = str(server / DEFAULT_SAVES_REL)

            if not is_public_ipv4(str(self.state.get("public_ipv4") or "")):
                public_ip = _public_ipv4_from_settings(server)
                if public_ip:
                    self.state["public_ipv4"] = public_ip

        if not self.state.get("save_folder") and server is not None:
            self.state["save_folder"] = str(server / DEFAULT_SAVES_REL)

        client_path = str(self.state.get("client_config_path") or "")
        if os.name == "nt":
            if not client_path or client_path.startswith("/"):
                local = os.environ.get("LOCALAPPDATA")
                if local:
                    self.state["client_config_path"] = str(
                        Path(local) / "Astro/Saved/Config/WindowsNoEditor/Engine.ini"
                    )
        else:
            if not client_path or not Path(client_path).is_file() or re.match(r"^[A-Za-z]:", client_path):
                self.state["client_config_path"] = _linux_client_config()

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(
            json.dumps(self.state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        os.replace(tmp, self.path)

    def update(self, **values: Any) -> None:
        self.state.update(values)
        self.save()

    @property
    def server_dir(self) -> Optional[Path]:
        value = self.state.get("server_dir")
        return Path(value) if value else None

    @property
    def save_folder(self) -> Optional[Path]:
        value = self.state.get("save_folder")
        return Path(value) if value else None

    def server_paths(self) -> dict[str, Optional[Path]]:
        server = self.server_dir
        if server is None:
            return {"server_dir": None, "settings": None, "engine": None, "default_saves": None}
        return {
            "server_dir": server,
            "settings": server / SETTINGS_REL,
            "engine": server / ENGINE_REL,
            "default_saves": server / DEFAULT_SAVES_REL,
        }
