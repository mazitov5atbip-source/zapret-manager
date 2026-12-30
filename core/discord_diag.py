"""Диагностика Discord: API, Gateway WebSocket, CDN и изображения.

Голосовая связь (RTC) достоверно не проверяется без клиента и не выдаётся за
рабочую: её состояние — UNKNOWN. Пользовательские токены не используются.
"""

from __future__ import annotations

import base64
import json
import os
import socket
import ssl
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from . import health

API_URL = "https://discord.com/api/v10/gateway"
CDN_IMAGE_URL = "https://cdn.discordapp.com/embed/avatars/0.png"
GATEWAY_HOST = "gateway.discord.gg"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _ssl_context() -> ssl.SSLContext:
    return ssl.create_default_context()


def _http_get(url: str, timeout: float, limit: int = 65536) -> tuple[int, bytes, float]:
    started = time.perf_counter()
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept": "*/*", "Cache-Control": "no-cache"}
    )
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=_ssl_context()),
    )
    try:
        with opener.open(request, timeout=timeout) as response:
            status = int(getattr(response, "status", 200))
            data = response.read(limit)
            return status, data, time.perf_counter() - started
    except urllib.error.HTTPError as exc:
        return int(exc.code), b"", time.perf_counter() - started


def _error_detail(exc: Exception) -> str:
    reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    if isinstance(reason, socket.gaierror):
        return "DNS не находит домен"
    if isinstance(reason, ssl.SSLError):
        return f"TLS: {str(reason)[:100]}"
    if isinstance(reason, (TimeoutError, socket.timeout)):
        return "таймаут"
    if isinstance(reason, ConnectionResetError) or getattr(reason, "winerror", None) == 10054:
        return "соединение сброшено (WinError 10054)"
    return (str(reason) or type(reason).__name__)[:120]


def check_api(timeout: float = 6.0) -> dict[str, object]:
    started = time.perf_counter()
    try:
        status, data, _ = _http_get(API_URL, timeout)
        ms = int((time.perf_counter() - started) * 1000)
        if status == 200:
            payload = json.loads(data.decode("utf-8", errors="replace"))
            url = str(payload.get("url") or "")
            if url.startswith("wss://"):
                return {"state": health.HealthState.HEALTHY.value, "ms": ms, "detail": url, "error": ""}
            return {"state": health.HealthState.DEGRADED.value, "ms": ms, "detail": "", "error": "некорректный ответ API"}
        if status == 429:
            return {"state": health.HealthState.DEGRADED.value, "ms": ms, "detail": "", "error": "HTTP 429 (лимит запросов)"}
        return {"state": health.HealthState.FAILED.value, "ms": ms, "detail": "", "error": f"HTTP {status}"}
    except Exception as exc:  # noqa: BLE001
        return {
            "state": health.HealthState.FAILED.value,
            "ms": None,
            "detail": "",
            "error": _error_detail(exc),
        }


def _recv_exact(sock: socket.socket, size: int) -> bytes:
    chunks = bytearray()
    while len(chunks) < size:
        part = sock.recv(size - len(chunks))
        if not part:
            break
        chunks.extend(part)
    return bytes(chunks)


def check_gateway_ws(timeout: float = 6.0) -> dict[str, object]:
    """Открывает WebSocket до Gateway и ждёт HELLO (op=10). Без токена."""
    started = time.perf_counter()
    sock: socket.socket | None = None
    tls: ssl.SSLSocket | None = None
    try:
        sock = socket.create_connection((GATEWAY_HOST, 443), timeout=timeout)
        sock.settimeout(timeout)
        tls = _ssl_context().wrap_socket(sock, server_hostname=GATEWAY_HOST)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        request = (
            "GET /?v=10&encoding=json HTTP/1.1\r\n"
            f"Host: {GATEWAY_HOST}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            f"User-Agent: {USER_AGENT}\r\n\r\n"
        ).encode("ascii")
        tls.sendall(request)
        buffer = b""
        while b"\r\n\r\n" not in buffer and len(buffer) < 65536:
            chunk = tls.recv(4096)
            if not chunk:
                break
            buffer += chunk
        head, _, rest = buffer.partition(b"\r\n\r\n")
        first = head.split(b"\r\n", 1)[0].decode("latin-1", "replace")
        if " 101 " not in first:
            return {
                "state": health.HealthState.FAILED.value,
                "ms": int((time.perf_counter() - started) * 1000),
                "detail": "",
                "error": first[:80] or "WebSocket upgrade отклонён",
            }
        frame = rest
        while len(frame) < 2:
            chunk = tls.recv(4096)
            if not chunk:
                raise ConnectionError("поток закрыт до HELLO")
            frame += chunk
        opcode = frame[0] & 0x0F
        if opcode == 0x8:
            return {"state": health.HealthState.FAILED.value, "ms": None, "detail": "", "error": "WebSocket закрыт сервером"}
        length = frame[1] & 0x7F
        offset = 2
        if length == 126:
            while len(frame) < 4:
                frame += tls.recv(4096)
            length = int.from_bytes(frame[2:4], "big")
            offset = 4
        elif length == 127:
            while len(frame) < 10:
                frame += tls.recv(4096)
            length = int.from_bytes(frame[2:10], "big")
            offset = 10
        while len(frame) < offset + length:
            chunk = tls.recv(4096)
            if not chunk:
                break
            frame += chunk
        payload = frame[offset: offset + length].decode("utf-8", errors="replace")
        data = json.loads(payload)
        op = data.get("op")
        ms = int((time.perf_counter() - started) * 1000)
        if op == 10:
            hb = (data.get("d") or {}).get("heartbeat_interval")
            return {
                "state": health.HealthState.HEALTHY.value,
                "ms": ms,
                "detail": f"HELLO op=10, heartbeat={hb}",
                "error": "",
            }
        return {
            "state": health.HealthState.DEGRADED.value,
            "ms": ms,
            "detail": f"op={op}",
            "error": "неожиданное первое сообщение Gateway",
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "state": health.HealthState.FAILED.value,
            "ms": None,
            "detail": "",
            "error": _error_detail(exc),
        }
    finally:
        for obj in (tls, sock):
            if obj is not None:
                try:
                    obj.close()
                except OSError:
                    pass


def check_cdn_image(timeout: float = 6.0) -> dict[str, object]:
    started = time.perf_counter()
    try:
        status, data, _ = _http_get(CDN_IMAGE_URL, timeout, 32768)
        ms = int((time.perf_counter() - started) * 1000)
        if status == 200 and len(data) >= 100:
            return {"state": health.HealthState.HEALTHY.value, "ms": ms, "detail": f"{len(data)} байт", "error": ""}
        return {
            "state": health.HealthState.FAILED.value,
            "ms": ms,
            "detail": f"{len(data)} байт",
            "error": f"HTTP {status}" if status != 200 else "пустое изображение",
        }
    except Exception as exc:  # noqa: BLE001
        return {"state": health.HealthState.FAILED.value, "ms": None, "detail": "", "error": _error_detail(exc)}


def check_discord(timeout: float = 6.0, deep: bool = False) -> dict[str, object]:
    components = {
        "api": {**check_api(timeout), "label": "Discord API"},
        "gateway_ws": {**check_gateway_ws(timeout), "label": "Discord Gateway (WebSocket)"},
        "cdn_image": {**check_cdn_image(timeout), "label": "Discord CDN / изображения"},
        "voice": {
            "state": health.HealthState.UNKNOWN.value,
            "ms": None,
            "detail": "голосовой канал (RTC) недоступен для достоверной проверки без клиента",
            "error": "",
            "label": "Голосовая связь (RTC)",
        },
    }
    # Голос (RTC) без клиента достоверно не проверяется и не влияет на итог:
    # он показывается отдельно как UNKNOWN.
    overall = health.combine(
        [str(components[key]["state"]) for key in ("api", "gateway_ws", "cdn_image")]
    )
    return {
        "state": overall.value,
        "components": components,
        "deep": bool(deep),
        "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
