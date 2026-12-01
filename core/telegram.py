"""Помощник для Telegram: разбор и проверка MTProto/SOCKS-прокси.

DPI-обход не помогает, когда провайдер блокирует IP Telegram целиком.
В этом случае нужен туннель: MTProto-прокси или SOCKS5 (например, от VPN).
Модуль разбирает ссылки Telegram и проверяет доступность сервера прокси.
"""

from __future__ import annotations

import socket
import urllib.parse
from dataclasses import dataclass


@dataclass(frozen=True)
class ProxyLink:
    kind: str  # "mtproto" | "socks"
    url: str  # канонический tg://-URL
    host: str
    port: int
    secret: str = ""


def _int_port(value: str | None) -> int | None:
    if not value:
        return None
    try:
        port = int(value)
    except ValueError:
        return None
    return port if 1 <= port <= 65535 else None


def parse_proxy(text: str) -> ProxyLink | None:
    """Принимает tg://proxy, tg://socks, https://t.me/proxy|socks, host:port[:secret]."""
    raw = (text or "").strip()
    if not raw:
        return None

    lowered = raw.lower()
    if lowered.startswith(("tg://", "https://t.me/", "http://t.me/", "https://telegram.me/", "http://telegram.me/")):
        parsed = urllib.parse.urlparse(raw.replace("tg://", "https://t.me/", 1))
        path = parsed.path.strip("/").lower()
        query = urllib.parse.parse_qs(parsed.query)
        kind = "socks" if path.startswith("socks") else "mtproto"
        host = (query.get("server") or [""])[0].strip()
        port = _int_port((query.get("port") or [""])[0])
        secret = (query.get("secret") or [""])[0].strip()
        if not host or not port:
            return None
        if kind == "mtproto" and not secret:
            return None
        if kind == "mtproto":
            url = f"tg://proxy?server={urllib.parse.quote(host)}&port={port}&secret={urllib.parse.quote(secret)}"
        else:
            user = (query.get("user") or [""])[0].strip()
            password = (query.get("pass") or [""])[0].strip()
            params = f"server={urllib.parse.quote(host)}&port={port}"
            if user:
                params += f"&user={urllib.parse.quote(user)}"
            if password:
                params += f"&pass={urllib.parse.quote(password)}"
            url = f"tg://socks?{params}"
        return ProxyLink(kind=kind, url=url, host=host, port=port, secret=secret)

    # Короткая запись: host:port:secret (MTProto) или host:port (SOCKS5).
    parts = raw.split(":")
    if len(parts) == 3:
        host, port_text, secret = parts[0].strip(), parts[1].strip(), parts[2].strip()
        port = _int_port(port_text)
        if host and port and secret:
            url = (
                f"tg://proxy?server={urllib.parse.quote(host)}&port={port}"
                f"&secret={urllib.parse.quote(secret)}"
            )
            return ProxyLink("mtproto", url, host, port, secret)
        return None
    if len(parts) == 2:
        host, port_text = parts[0].strip(), parts[1].strip()
        port = _int_port(port_text)
        if host and port:
            return ProxyLink("socks", f"tg://socks?server={urllib.parse.quote(host)}&port={port}", host, port)
    return None


def check_proxy(link: ProxyLink, timeout: float = 5.0) -> tuple[bool, str]:
    """Проверяет, что сервер и порт прокси вообще доступны из этой сети."""
    try:
        with socket.create_connection((link.host, link.port), timeout=timeout):
            pass
    except OSError as exc:
        return False, f"Прокси {link.host}:{link.port} недоступен: {exc}"
    kind = "MTProto" if link.kind == "mtproto" else "SOCKS5"
    return True, (
        f"{kind}-прокси {link.host}:{link.port} доступен. "
        "Нажмите «Открыть в Telegram» и подтвердите включение прокси."
    )
