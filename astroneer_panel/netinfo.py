"""Small, platform-independent network discovery helpers.

Keeping these helpers separate avoids a circular import between
``config_service`` (which needs to resolve the public IPv4 when writing
``PublicIP``) and ``network`` (which provides the diagnostic UI).
"""

from __future__ import annotations

import ipaddress
import urllib.error
import urllib.request
from typing import Optional

_IPV4_LOOKUP_URLS = (
    "https://api4.ipify.org",
    "https://v4.ident.me",
)


def fetch_external_ipv4(timeout: float = 4.0) -> Optional[str]:
    """Return the public IPv4 address seen by an external service, if any."""
    for url in _IPV4_LOOKUP_URLS:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "AstroneerPanel/1.1"})
            with urllib.request.urlopen(req, timeout=timeout) as response:
                text = response.read(128).decode("ascii", errors="ignore").strip()
            ip = ipaddress.IPv4Address(text)
            if ip.is_global:
                return str(ip)
        except (OSError, ValueError, urllib.error.URLError):
            continue
    return None


def is_public_ipv4(value: str) -> bool:
    """Whether *value* is a globally routable IPv4 address."""
    try:
        return ipaddress.IPv4Address((value or "").strip()).is_global
    except ValueError:
        return False


def normalize_public_ipv4(value: str) -> str:
    """Validate and normalize a public IPv4 string.

    Raises ``ValueError`` with a user-facing message when the address is not
    suitable for the Astroneer dedicated server's ``PublicIP`` field.
    """
    text = (value or "").strip()
    try:
        ip = ipaddress.IPv4Address(text)
    except ValueError as exc:
        raise ValueError("公网 IPv4 地址格式不正确") from exc
    if not ip.is_global:
        raise ValueError("PublicIP 必须是公网 IPv4 地址；不能使用 127.0.0.1、内网地址或 IPv6 地址")
    return str(ip)
