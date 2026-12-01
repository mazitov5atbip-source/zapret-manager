"""Диагностика DNS: системный резолв против DoH (без изменения настроек)."""

from __future__ import annotations

import json
import socket
import ssl
import urllib.parse
import urllib.request

DOMAINS = {
    "discord.com": "Discord",
    "www.youtube.com": "YouTube",
    "web.telegram.org": "Telegram",
    "web.whatsapp.com": "WhatsApp",
    "www.instagram.com": "Instagram",
}
BAD_IPS = {"0.0.0.0", "127.0.0.1", "::", "::1"}


def _system(host: str) -> set[str]:
    try:
        return {
            item[4][0]
            for item in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        }
    except OSError:
        return set()


def _doh(host: str, timeout: float) -> set[str]:
    url = "https://cloudflare-dns.com/dns-query?" + urllib.parse.urlencode(
        {"name": host, "type": "A"}
    )
    request = urllib.request.Request(url, headers={"accept": "application/dns-json"})
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=ssl.create_default_context()),
    )
    try:
        with opener.open(request, timeout=timeout) as response:
            data = json.loads(response.read())
        return {
            str(item.get("data"))
            for item in data.get("Answer", [])
            if item.get("type") == 1
        }
    except Exception:  # noqa: BLE001
        return set()


def check(timeout: float = 5.0) -> list[dict[str, object]]:
    """Возвращает список {name, host, system, doh, status}."""
    results: list[dict[str, object]] = []
    for host, name in DOMAINS.items():
        system = _system(host)
        doh = _doh(host, timeout)
        if not system and doh:
            status = "fail"
        elif system & BAD_IPS:
            status = "poisoned"
        elif not system and not doh:
            status = "unresolved"
        else:
            status = "ok"
        results.append(
            {
                "name": name,
                "host": host,
                "system": sorted(system),
                "doh": sorted(doh),
                "status": status,
            }
        )
    return results


def warnings(results: list[dict[str, object]]) -> list[str]:
    messages: list[str] = []
    for item in results:
        if item["status"] == "fail":
            messages.append(
                f"{item['name']}: системный DNS не отвечает, DoH отвечает"
            )
        elif item["status"] == "poisoned":
            messages.append(
                f"{item['name']}: подозрительный ответ DNS {item['system']}"
            )
    return messages
