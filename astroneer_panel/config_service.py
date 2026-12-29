"""Read, validate and persist the Astroneer configuration files."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .ini import IniFile
from .netinfo import fetch_external_ipv4, normalize_public_ipv4
from .server import ServerManager
from .state import (
    DEFAULT_SAVES_REL,
    ENGINE_REL,
    SERVER_EXE,
    SETTINGS_REL,
    StateStore,
    settings_section,
)

MODE_BRIDGE = "bridge"
MODE_DIRECT = "direct"

NUMERIC_FIELDS = {
    "MaxServerFramerate",
    "MaxServerIdleFramerate",
    "AutoSaveGameInterval",
    "BackupSaveGamesInterval",
    "PlayerActivityTimeout",
    "ConsolePort",
    "MaximumPlayerCount",
    "HeartbeatInterval",
}
BOOLEAN_FIELDS = {
    "bLoadAutoSave",
    "bWaitForPlayersBeforeShutdown",
    "bDisableServerTravel",
    "DenyUnlistedPlayers",
    "VerbosePlayerProperties",
}
# These are managed from dedicated fields on the panel.
MANAGED_FIELDS = {"PublicIP", "ServerName"}
KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*$")


class ConfigError(Exception):
    pass


def read_config(store: StateStore, manager: ServerManager) -> dict[str, Any]:
    astro_ini = manager.read_astro_settings()
    engine_ini = manager.read_engine()
    astro = astro_ini.section(settings_section(astro_ini)) if astro_ini else {}
    engine = {
        "port": manager.game_port(),
        "ipv6_enabled": manager.ipv6_enabled(),
        "net_disable_ipv6_present": bool(
            engine_ini and engine_ini.get("SystemSettings", "net.DisableIPv6", "") not in ("", None)
        ),
    }
    paths = store.server_paths()
    return {
        "panel": {
            "server_dir": str(store.server_dir) if store.server_dir else "",
            "save_folder": str(store.save_folder) if store.save_folder else "",
            "server_name": store.state.get("server_name") or "",
            "public_domain": store.state.get("public_domain") or "",
            "public_ipv4": store.state.get("public_ipv4") or "",
            "connection_mode": store.state.get("connection_mode") or MODE_DIRECT,
            "client_config_path": store.state.get("client_config_path") or "",
        },
        "astro": astro,
        "engine": engine,
        "locked": manager.is_running(),
        "paths": {
            "settings": str(paths["settings"]) if paths["settings"] else None,
            "engine": str(paths["engine"]) if paths["engine"] else None,
            "default_saves": str(paths["default_saves"]) if paths["default_saves"] else None,
        },
        "rcon": manager.rcon_config(),
    }


def _validate_server_dir(value: str) -> Path:
    if not value or not value.strip():
        raise ConfigError("服务器目录不能为空")
    path = Path(value.strip()).expanduser()
    if not path.is_absolute():
        raise ConfigError("服务器目录必须是绝对路径")
    if not path.exists():
        raise ConfigError(f"服务器目录不存在：{path}")
    if not (path / SERVER_EXE).is_file():
        raise ConfigError(f"该目录下没有 {SERVER_EXE}：{path}")
    if not (path / SETTINGS_REL).is_file():
        raise ConfigError(f"缺少配置文件：{path / SETTINGS_REL}")
    if not (path / ENGINE_REL).is_file():
        raise ConfigError(f"缺少配置文件：{path / ENGINE_REL}")
    return path


def _validate_save_folder(value: str) -> Path:
    if not value or not value.strip():
        raise ConfigError("存档目录不能为空")
    path = Path(value.strip()).expanduser()
    if not path.is_absolute():
        raise ConfigError("存档目录必须是绝对路径")
    return path


def _coerce_astro_value(key: str, value: Any) -> str:
    if not KEY_RE.match(key):
        raise ConfigError(f"非法的配置项名称：{key}")
    if isinstance(value, bool):
        value = "True" if value else "False"
    if value is None:
        value = ""
    if isinstance(value, (list, dict)):
        raise ConfigError(f"配置项 {key} 的值格式不正确")
    text = str(value).strip()
    if "\n" in text or "\r" in text:
        raise ConfigError(f"配置项 {key} 不能包含换行")
    if key in BOOLEAN_FIELDS:
        lowered = text.lower()
        if lowered in {"1", "true", "yes", "on"}:
            return "True"
        if lowered in {"0", "false", "no", "off", ""}:
            return "False"
        raise ConfigError(f"配置项 {key} 需要 True/False")
    if key in NUMERIC_FIELDS:
        if text == "":
            if key == "ConsolePort":
                return "0"
            raise ConfigError(f"配置项 {key} 不能为空")
        try:
            number = float(text)
        except ValueError as exc:
            raise ConfigError(f"配置项 {key} 必须是数字") from exc
        if key == "ConsolePort":
            if not (number.is_integer() and 0 <= number <= 65535):
                raise ConfigError("ConsolePort 必须在 0-65535 之间")
            return str(int(number))
        if key == "MaximumPlayerCount":
            if not (number.is_integer() and 1 <= number <= 128):
                raise ConfigError("最大玩家数必须在 1-128 之间")
            return str(int(number))
        if number < 0:
            raise ConfigError(f"配置项 {key} 不能为负数")
        if number.is_integer():
            return str(int(number))
        return str(number)
    return text


def public_ip_for_mode(mode: str, domain: str, public_ipv4: str = "") -> str:
    """Return the value that must be written to ``PublicIP``.

    ``direct`` is the current native-IPv6 mode.  Astroneer needs a real public
    IPv4 in ``PublicIP``; the IPv6 address is used for the game connection when
    the client supports it.  The old ``bridge`` mode is kept only for legacy
    configurations and writes loopback (which new servers reject at runtime).
    """
    if mode == MODE_DIRECT:
        if not public_ipv4:
            raise ConfigError("IPv6 原生模式需要服务器的公网 IPv4 地址")
        return public_ipv4
    if mode == MODE_BRIDGE:
        if not domain:
            raise ConfigError("旧版桥接模式需要填写 IPv6 域名")
        return "127.0.0.1"
    raise ConfigError("未知的联机模式")


def save_config(
    store: StateStore, manager: ServerManager, payload: dict[str, Any]
) -> dict[str, Any]:
    if manager.is_running():
        raise ConfigError("请先停止服务器，再修改配置文件（服务器运行时会覆盖 INI 修改）")

    panel = payload.get("panel") or {}
    if not isinstance(panel, dict):
        raise ConfigError("panel 参数格式不正确")
    astro_in = payload.get("astro") or {}
    if not isinstance(astro_in, dict):
        raise ConfigError("astro 参数格式不正确")
    engine_in = payload.get("engine") or {}
    if not isinstance(engine_in, dict):
        raise ConfigError("engine 参数格式不正确")

    current_dir = store.server_dir
    target_server = _validate_server_dir(str(panel.get("server_dir") or (current_dir or "")))
    save_folder = _validate_save_folder(str(panel.get("save_folder") or store.save_folder or ""))
    server_name = str(panel.get("server_name") or store.state.get("server_name") or "").strip()
    if not server_name:
        raise ConfigError("服务器名称不能为空")
    domain_value = panel["public_domain"] if "public_domain" in panel else store.state.get("public_domain", "")
    domain = str(domain_value or "").strip()
    if domain and not re.fullmatch(
        r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+",
        domain,
    ):
        raise ConfigError("联机域名格式不正确")
    mode = str(panel.get("connection_mode") or store.state.get("connection_mode") or MODE_DIRECT)
    if mode not in {MODE_DIRECT, MODE_BRIDGE}:
        raise ConfigError("未知的联机模式")
    public_ipv4_value = (
        panel["public_ipv4"] if "public_ipv4" in panel else store.state.get("public_ipv4", "")
    )
    public_ipv4 = str(public_ipv4_value or "").strip()
    if mode == MODE_DIRECT:
        if not public_ipv4:
            public_ipv4 = fetch_external_ipv4() or ""
        if not public_ipv4:
            raise ConfigError(
                "无法自动获取服务器公网 IPv4；请在联机页手动填写 PublicIP 后再保存"
            )
        try:
            public_ipv4 = normalize_public_ipv4(public_ipv4)
        except ValueError as exc:
            raise ConfigError(str(exc)) from exc
    elif public_ipv4:
        try:
            public_ipv4 = normalize_public_ipv4(public_ipv4)
        except ValueError as exc:
            raise ConfigError(str(exc)) from exc

    public_ip = public_ip_for_mode(mode, domain, public_ipv4)

    # The dedicated server (at least 1.47.x) ignores -SAVEFOLDER and writes
    # into the installation tree.  Always keep the panel pointed at the
    # directory the server actually uses.
    real_save_folder = target_server / DEFAULT_SAVES_REL

    game_port = engine_in.get("port", manager.game_port())
    if game_port in (None, ""):
        raise ConfigError("游戏端口不能为空")
    try:
        game_port_int = int(game_port)
    except (TypeError, ValueError) as exc:
        raise ConfigError("游戏端口必须是整数") from exc
    if not (1 <= game_port_int <= 65535):
        raise ConfigError("游戏端口必须在 1-65535 之间")
    ipv6_enabled = bool(engine_in.get("ipv6_enabled", True))

    astro_path = target_server / SETTINGS_REL
    engine_path = target_server / ENGINE_REL
    astro_ini = IniFile(astro_path)
    engine_ini = IniFile(engine_path)
    astro_section = settings_section(astro_ini)
    if not astro_ini.path or not astro_ini.path.exists():
        raise ConfigError(f"无法读取 {astro_path}")
    if not engine_ini.path or not engine_ini.path.exists():
        raise ConfigError(f"无法读取 {engine_path}")

    warnings: list[str] = []
    if mode == MODE_BRIDGE:
        warnings.append(
            "旧版桥接模式把 PublicIP 写成 127.0.0.1，当前服务器可能因此自动退出；请改用 IPv6 原生模式。"
        )
    if save_folder != real_save_folder:
        warnings.append(
            f"服务器实际使用 {real_save_folder}（-SAVEFOLDER 在 1.47.x 中不生效）；已改用该目录。"
        )

    # Apply form fields, skipping panel-managed keys.
    normalized_astro: dict[str, str] = {}
    for key, raw in astro_in.items():
        if key in MANAGED_FIELDS:
            continue
        normalized_astro[key] = _coerce_astro_value(str(key), raw)
    normalized_astro["ServerName"] = server_name
    normalized_astro["PublicIP"] = public_ip
    for key, value in normalized_astro.items():
        astro_ini.set(astro_section, key, value)
    engine_ini.set("URL", "Port", str(game_port_int))
    engine_ini.set("SystemSettings", "net.DisableIPv6", "0" if ipv6_enabled else "1")

    console_port = astro_ini.get(astro_section, "ConsolePort", "0") or "0"
    console_password = astro_ini.get(astro_section, "ConsolePassword", "") or ""
    if console_port != "0" and not console_password:
        warnings.append("已启用 RCON 端口，但 ConsolePassword 为空。建议设置强密码。")

    # Back up then write.
    astro_backup = astro_ini.save(backup_dir=store.backup_dir)
    engine_backup = engine_ini.save(backup_dir=store.backup_dir)

    store.state.update(
        {
            "server_dir": str(target_server),
            "save_folder": str(real_save_folder),
            "server_name": server_name,
            "public_domain": domain,
            "public_ipv4": public_ipv4,
            "connection_mode": mode,
        }
    )
    store.save()
    manager.force_refresh()
    return {
        "ok": True,
        "warnings": warnings,
        "backups": [
            str(p) if p else None for p in (astro_backup, engine_backup)
        ],
        "config": read_config(store, manager),
    }
