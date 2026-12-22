"""Обновление hosts из Flowseal/zapret-discord-youtube (.service/hosts).

Файл ``.service/hosts`` репозитория Flowseal содержит привязки для веб-версии
Telegram (t.me, telesco.pe и т.д.) и Discord (discord.com, cdn.discordapp.com).
Модуль скачивает его с GitHub (напрямую, через зеркала или локальный WARP),
проверяет формат и идемпотентно обновляет в hosts отдельный блок между
маркерами ``# ZapretManager Telegram/Discord begin`` и
``# ZapretManager Telegram/Discord end``. Остальные записи файла (Tailscale,
GearUP и всё, что добавил пользователь) сохраняются без изменений.
"""

from __future__ import annotations

import base64
import ipaddress
import json
import os
import re
import socket
import ssl
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import Callable
from urllib.parse import urljoin, urlsplit

from . import paths
from .version import APP_VERSION

PAGE_URL = "https://github.com/Flowseal/zapret-discord-youtube/blob/main/.service/hosts"
RAW_URL = (
    "https://raw.githubusercontent.com/Flowseal/zapret-discord-youtube/"
    "refs/heads/main/.service/hosts"
)
# Основной источник — raw.githubusercontent.com; зеркала и GitHub API — запасные.
SOURCE_URLS: tuple[str, ...] = (
    RAW_URL,
    "https://raw.githubusercontent.com/Flowseal/zapret-discord-youtube/main/.service/hosts",
    "https://cdn.jsdelivr.net/gh/Flowseal/zapret-discord-youtube@main/.service/hosts",
    "https://api.github.com/repos/Flowseal/zapret-discord-youtube/contents/.service/hosts?ref=main",
)
HOSTS_PATH = (
    Path(os.environ.get("SystemRoot", r"C:\Windows"))
    / "System32"
    / "drivers"
    / "etc"
    / "hosts"
)
BLOCK_BEGIN = "# ZapretManager Telegram/Discord begin"
BLOCK_END = "# ZapretManager Telegram/Discord end"
SOURCE_NOTE = f"# Источник: {PAGE_URL}"
USER_AGENT = f"ZapretManager/{APP_VERSION}"
CREATE_NO_WINDOW = 0x08000000
MAX_BYTES = 1024 * 1024
MAX_ENTRIES = 10_000

_BLOCK_RE = re.compile(
    r"\r?\n?" + re.escape(BLOCK_BEGIN) + r".*?" + re.escape(BLOCK_END) + r"\r?\n?",
    re.S,
)
_HOST_RE = re.compile(
    r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$"
)

Entry = tuple[str, str]  # (IP-адрес, домен)


class FlowsealHostsError(RuntimeError):
    """Ошибка загрузки или проверки .service/hosts."""


# ------------------------------------------------------------------ parsing
def _is_telegram_host(host: str) -> bool:
    return (
        "telegram" in host
        or host == "t.me"
        or host.endswith(".t.me")
        or "telesco.pe" in host
        or host == "tg.dev"
        or host.endswith(".tg.dev")
    )


def _is_discord_host(host: str) -> bool:
    return "discord" in host


def parse_hosts_file(text: str) -> list[Entry]:
    """Проверяет содержимое .service/hosts и возвращает список (IP, домен)."""
    if not isinstance(text, str) or not text.strip():
        raise FlowsealHostsError("пустой ответ")
    head = text[:512].lstrip().lower()
    if head.startswith("<!doctype") or head.startswith("<html"):
        raise FlowsealHostsError("вместо hosts получена HTML-страница")
    entries: list[Entry] = []
    seen: set[tuple[str, str]] = set()
    for number, raw_line in enumerate(text.splitlines(), 1):
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) != 2:
            raise FlowsealHostsError(f"строка {number}: ожидался формат «IP домен»")
        ip_text, host = parts
        try:
            ip = str(ipaddress.ip_address(ip_text))
        except ValueError as exc:
            raise FlowsealHostsError(
                f"строка {number}: некорректный IP-адрес «{ip_text}»"
            ) from exc
        host = host.lower().rstrip(".")
        if not _HOST_RE.match(host):
            raise FlowsealHostsError(
                f"строка {number}: некорректный домен «{host}»"
            )
        key = (ip, host)
        if key not in seen:
            seen.add(key)
            entries.append(key)
        if len(entries) > MAX_ENTRIES:
            raise FlowsealHostsError("слишком много записей в .service/hosts")
    if len(entries) < 2:
        raise FlowsealHostsError("в .service/hosts слишком мало записей")
    if not any(_is_telegram_host(host) for _, host in entries):
        raise FlowsealHostsError("в .service/hosts нет доменов Telegram")
    if not any(_is_discord_host(host) for _, host in entries):
        raise FlowsealHostsError("в .service/hosts нет доменов Discord")
    return entries


def build_block(entries: list[Entry]) -> str:
    """Собирает блок для hosts (переводы строк LF; при записи → CRLF)."""
    lines = [BLOCK_BEGIN, SOURCE_NOTE]
    lines.extend(f"{ip} {host}" for ip, host in entries)
    lines.append(BLOCK_END)
    return "\n".join(lines)


def count_entries(entries: list[Entry]) -> dict[str, int]:
    telegram = sum(1 for _, host in entries if _is_telegram_host(host))
    discord = sum(1 for _, host in entries if _is_discord_host(host))
    return {
        "entries": len(entries),
        "telegram": telegram,
        "discord": discord,
        "other": len(entries) - telegram - discord,
    }


# ---------------------------------------------------------------- hosts file
def _read_raw() -> bytes:
    try:
        return HOSTS_PATH.read_bytes()
    except FileNotFoundError:
        return b""


def current_status() -> dict[str, object]:
    """Текущее состояние блока Telegram/Discord в hosts (без сети)."""
    raw = _read_raw()
    text = raw.decode("utf-8", errors="surrogateescape")
    match = _BLOCK_RE.search(text)
    if not match:
        return {
            "present": False,
            "entries": 0,
            "telegram": 0,
            "discord": 0,
            "other": 0,
        }
    entries: list[Entry] = []
    for line in match.group(0).splitlines():
        item = line.strip()
        if not item or item.startswith("#"):
            continue
        parts = item.split()
        if len(parts) >= 2:
            entries.append((parts[0], parts[1].lower()))
    return {"present": True, **count_entries(entries)}


def _backup_hosts(raw: bytes, log: Callable[[str, str], None] | None = None) -> Path | None:
    try:
        backup_dir = paths.data_dir() / "backup"
        backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        target = backup_dir / f"hosts-flowseal-{stamp}.bak"
        counter = 1
        while target.exists():
            target = backup_dir / f"hosts-flowseal-{stamp}-{counter}.bak"
            counter += 1
        target.write_bytes(raw)
        old_backups = sorted(backup_dir.glob("hosts-flowseal-*.bak"))
        for stale in old_backups[:-10]:
            try:
                stale.unlink()
            except OSError:
                pass
        return target
    except OSError as exc:
        if log:
            log("WARN", f"Hosts: не удалось сохранить резервную копию ({exc})")
        return None


def _flush_dns() -> None:
    if os.name != "nt":
        return
    try:
        subprocess.run(
            ["ipconfig", "/flushdns"],
            capture_output=True,
            timeout=20,
            creationflags=CREATE_NO_WINDOW,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def apply_entries(
    entries: list[Entry],
    log: Callable[[str, str], None] | None = None,
    backup: bool = True,
) -> bool:
    """Идемпотентно прописывает блок в hosts. True — файл изменён."""
    if not entries:
        raise FlowsealHostsError("пустой список записей")
    raw = _read_raw()
    existing = raw.decode("utf-8", errors="surrogateescape")
    base = _BLOCK_RE.sub("\n", existing).rstrip("\r\n")
    block = build_block(entries).replace("\n", "\r\n")
    new_text = (base + "\r\n\r\n" if base else "") + block + "\r\n"
    # surrogateescape сохраняет любые не-UTF-8 байты (старые ANSI-комментарии).
    new_bytes = new_text.encode("utf-8", errors="surrogateescape")
    if new_bytes == raw:
        return False
    if backup and raw:
        _backup_hosts(raw, log)
    HOSTS_PATH.write_bytes(new_bytes)
    _flush_dns()
    return True


# ------------------------------------------------------------------ network
def _decode_payload(data: bytes) -> str:
    """Декодирует сырой ответ raw GitHub или JSON GitHub API (base64)."""
    if len(data) > MAX_BYTES:
        raise FlowsealHostsError("ответ больше 1 МБ")
    stripped = data.lstrip()
    if stripped.startswith(b"{"):
        try:
            payload = json.loads(stripped.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise FlowsealHostsError("некорректный JSON GitHub API") from exc
        content = payload.get("content") if isinstance(payload, dict) else None
        if not isinstance(content, str):
            raise FlowsealHostsError("в ответе GitHub API нет content")
        try:
            if payload.get("encoding") == "base64":
                data = base64.b64decode(content)
            else:
                data = content.encode("utf-8")
        except (ValueError, TypeError) as exc:
            raise FlowsealHostsError("не удалось декодировать content") from exc
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise FlowsealHostsError("ответ не в кодировке UTF-8") from exc


def _fetch_direct(url: str, timeout: float) -> str:
    headers = {"User-Agent": USER_AGENT, "Accept": "*/*", "Cache-Control": "no-cache"}
    if "api.github.com" in url:
        headers["Accept"] = "application/vnd.github.raw+json"
    request = urllib.request.Request(url, headers=headers)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=timeout) as response:
        status = getattr(response, "status", 200)
        if status != 200:
            raise FlowsealHostsError(f"HTTP {status}")
        data = response.read(MAX_BYTES + 1)
    return _decode_payload(data)


def _decode_chunked(body: bytes) -> bytes:
    out = bytearray()
    index = 0
    while True:
        end = body.find(b"\r\n", index)
        if end < 0:
            raise FlowsealHostsError("оборван chunked-ответ")
        size_text = body[index:end].split(b";", 1)[0].strip()
        try:
            size = int(size_text, 16)
        except ValueError as exc:
            raise FlowsealHostsError("некорректный chunked-ответ") from exc
        index = end + 2
        if size == 0:
            break
        out.extend(body[index:index + size])
        index += size + 2
        if len(out) > MAX_BYTES:
            raise FlowsealHostsError("ответ больше 1 МБ")
    return bytes(out)


def _fetch_via_warp(url: str, timeout: float = 8.0) -> str:
    """Запасной путь: скачать raw-файл через локальный SOCKS5 usque (WARP)."""
    from . import gearup, youtube_proxy

    port = gearup._warp_socks_port()
    if port is None:
        raise FlowsealHostsError("локальный WARP (usque) не запущен")
    current = url
    for _redirect in range(4):
        parts = urlsplit(current)
        host = parts.hostname or ""
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        port_num = parts.port or 443
        if parts.scheme != "https" or not host:
            raise FlowsealHostsError("WARP: поддерживается только https")
        sock = youtube_proxy._socks5_connect(port, host, port_num, timeout)
        tls = None
        try:
            tls = ssl.create_default_context().wrap_socket(sock, server_hostname=host)
            tls.settimeout(timeout)
            request = (
                f"GET {path} HTTP/1.1\r\n"
                f"Host: {host}\r\n"
                f"User-Agent: {USER_AGENT}\r\n"
                "Accept: */*\r\n"
                "Accept-Encoding: identity\r\n"
                "Connection: close\r\n\r\n"
            ).encode("ascii")
            tls.sendall(request)
            buffer = b""
            while b"\r\n\r\n" not in buffer:
                chunk = tls.recv(65536)
                if not chunk:
                    raise FlowsealHostsError("соединение закрыто до ответа")
                buffer += chunk
                if len(buffer) > 262144:
                    raise FlowsealHostsError("слишком большой заголовок ответа")
            head, rest = buffer.split(b"\r\n\r\n", 1)
            lines = head.split(b"\r\n")
            status_parts = lines[0].decode("latin-1", "replace").split()
            if len(status_parts) < 2 or not status_parts[1].isdigit():
                raise FlowsealHostsError("некорректный ответ сервера")
            code = int(status_parts[1])
            headers: dict[str, str] = {}
            for line in lines[1:]:
                key, _, value = line.decode("latin-1", "replace").partition(":")
                headers[key.strip().lower()] = value.strip()
            if code in (301, 302, 303, 307, 308) and headers.get("location"):
                current = urljoin(current, headers["location"])
                continue
            if code != 200:
                raise FlowsealHostsError(f"HTTP {code}")
            body = bytearray(rest)
            while True:
                chunk = tls.recv(65536)
                if not chunk:
                    break
                body.extend(chunk)
                if len(body) > MAX_BYTES + 65536:
                    raise FlowsealHostsError("ответ больше 1 МБ")
            raw = bytes(body)
            if "chunked" in headers.get("transfer-encoding", "").lower():
                raw = _decode_chunked(raw)
            return _decode_payload(raw)
        finally:
            if tls is not None:
                try:
                    tls.close()
                except OSError:
                    pass
            else:
                try:
                    sock.close()
                except OSError:
                    pass
    raise FlowsealHostsError("WARP: слишком много перенаправлений")


def fetch_source(
    timeout: float = 7.0,
    log: Callable[[str, str], None] | None = None,
) -> tuple[list[Entry], str]:
    """Скачивает и проверяет .service/hosts. Возвращает (записи, источник)."""
    errors: list[str] = []
    for url in SOURCE_URLS:
        try:
            text = _fetch_direct(url, timeout)
            entries = parse_hosts_file(text)
            if log:
                log("DEBUG", f"Hosts Flowseal: скачан {url} ({len(entries)} записей)")
            return entries, url
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{url}: {exc}")
            if log:
                log("DEBUG", f"Hosts Flowseal: источник {url} недоступен ({exc})")
    try:
        text = _fetch_via_warp(RAW_URL, timeout=min(timeout, 8.0))
        entries = parse_hosts_file(text)
        if log:
            log("INFO", "Hosts Flowseal: прямой GitHub недоступен — .service/hosts скачан через WARP")
        return entries, RAW_URL + " (WARP)"
    except Exception as exc:  # noqa: BLE001
        errors.append(f"WARP: {exc}")
    raise FlowsealHostsError(
        "не удалось скачать .service/hosts с GitHub: " + "; ".join(errors[:4])
    )


def sync(
    timeout: float = 7.0,
    log: Callable[[str, str], None] | None = None,
) -> dict[str, object]:
    """Скачивает свежий .service/hosts и обновляет блок в hosts.

    Возвращает словарь статуса: present, entries, telegram, discord, other,
    changed, source. При ошибке сети/формата бросает FlowsealHostsError,
    не изменяя текущий hosts.
    """
    entries, source = fetch_source(timeout=timeout, log=log)
    changed = apply_entries(entries, log=log)
    return {
        "present": True,
        **count_entries(entries),
        "changed": changed,
        "source": source,
    }
