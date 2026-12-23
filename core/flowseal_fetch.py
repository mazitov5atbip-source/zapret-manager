"""Загрузка файлов с GitHub: напрямую, через зеркала и локальный WARP (usque).

Используется для автообновления hosts/IPSet (Flowseal/zapret-discord-youtube)
и как запасной путь для обновлений zapret и самого Zapret Manager, когда
raw.githubusercontent.com / api.github.com / codeload недоступны напрямую.
"""

from __future__ import annotations

import base64
import json
import socket
import ssl
import time
import urllib.request
from pathlib import Path
from typing import Callable, Iterable
from urllib.parse import urljoin, urlsplit

from .version import APP_VERSION

DEFAULT_MAX_BYTES = 1024 * 1024
USER_AGENT = f"ZapretManager/{APP_VERSION}"
Log = Callable[[str, str], None] | None


class FetchError(RuntimeError):
    """Ошибка загрузки файла."""


def _extract_content_bytes(data: bytes, max_bytes: int) -> bytes:
    """Если ответ — JSON GitHub API с base64 content, возвращает содержимое."""
    if len(data) > max_bytes:
        raise FetchError("ответ больше допустимого размера")
    stripped = data.lstrip()
    if stripped.startswith(b"{"):
        try:
            payload = json.loads(stripped.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise FetchError("некорректный JSON GitHub API") from exc
        content = payload.get("content") if isinstance(payload, dict) else None
        if isinstance(content, str):
            try:
                if payload.get("encoding") == "base64":
                    return base64.b64decode(content)
                return content.encode("utf-8")
            except (ValueError, TypeError) as exc:
                raise FetchError("не удалось декодировать content") from exc
    return data


def decode_text(data: bytes, max_bytes: int = DEFAULT_MAX_BYTES) -> str:
    raw = _extract_content_bytes(data, max_bytes)
    if len(raw) > max_bytes:
        raise FetchError("ответ больше допустимого размера")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise FetchError("ответ не в кодировке UTF-8") from exc


def _opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def fetch_direct_bytes(
    url: str,
    timeout: float,
    max_bytes: int = DEFAULT_MAX_BYTES,
    accept: str = "*/*",
) -> bytes:
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": accept,
        "Cache-Control": "no-cache",
    }
    if "api.github.com" in url and accept == "*/*":
        headers["Accept"] = "application/vnd.github.raw+json"
    request = urllib.request.Request(url, headers=headers)
    with _opener().open(request, timeout=timeout) as response:
        status = int(getattr(response, "status", 200))
        if status != 200:
            raise FetchError(f"HTTP {status}")
        data = response.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise FetchError("ответ больше допустимого размера")
    return _extract_content_bytes(data, max_bytes)


# ----------------------------------------------------------------- WARP socks5
def _warp_port() -> int | None:
    from . import gearup

    return gearup._warp_socks_port()


def _socks_connect(port: int, host: str, dest_port: int, timeout: float) -> socket.socket:
    from .youtube_proxy import _socks5_connect

    return _socks5_connect(port, host, dest_port, timeout)


def _recv_exact(sock: ssl.SSLSocket, size: int) -> bytes:
    chunks = bytearray()
    while len(chunks) < size:
        chunk = sock.recv(size - len(chunks))
        if not chunk:
            raise FetchError("соединение закрыто до получения данных")
        chunks.extend(chunk)
    return bytes(chunks)


def _read_line(sock: ssl.SSLSocket, limit: int = 4096) -> bytes:
    data = bytearray()
    while len(data) < limit:
        ch = sock.recv(1)
        if not ch:
            raise FetchError("соединение закрыто при чтении строки")
        data.extend(ch)
        if data.endswith(b"\r\n"):
            return bytes(data)
    raise FetchError("слишком длинная строка в chunked-ответе")


def _open_warp_request(
    url: str, timeout: float
) -> tuple[ssl.SSLSocket, bytes, int, bool, dict[str, str]]:
    """Открывает HTTPS GET через локальный SOCKS5 usque, следуя редиректам.

    Возвращает (tls-сокет, уже прочитанный хвост после заголовков,
    Content-Length или 0, chunked ли ответ, заголовки).
    """
    port = _warp_port()
    if port is None:
        raise FetchError("локальный WARP (usque) не запущен")
    current = url
    for _redirect in range(5):
        parts = urlsplit(current)
        host = parts.hostname or ""
        if parts.scheme != "https" or not host:
            raise FetchError("WARP: поддерживается только https")
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        dest_port = parts.port or 443
        sock = _socks_connect(port, host, dest_port, timeout)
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
                    raise FetchError("соединение закрыто до получения заголовков")
                buffer += chunk
                if len(buffer) > 262144:
                    raise FetchError("слишком большой заголовок ответа")
            head, rest = buffer.split(b"\r\n\r\n", 1)
            lines = head.split(b"\r\n")
            status_parts = lines[0].decode("latin-1", "replace").split()
            if len(status_parts) < 2 or not status_parts[1].isdigit():
                raise FetchError("некорректный ответ сервера")
            code = int(status_parts[1])
            headers: dict[str, str] = {}
            for line in lines[1:]:
                key, _, value = line.decode("latin-1", "replace").partition(":")
                headers[key.strip().lower()] = value.strip()
            if code in (301, 302, 303, 307, 308) and headers.get("location"):
                current = urljoin(current, headers["location"])
                tls.close()
                continue
            if code != 200:
                raise FetchError(f"HTTP {code}")
            return tls, rest, total_length(headers), "chunked" in headers.get(
                "transfer-encoding", ""
            ).lower(), headers
        except Exception:
            try:
                if tls is not None:
                    tls.close()
                else:
                    sock.close()
            except OSError:
                pass
            raise
    raise FetchError("WARP: слишком много перенаправлений")


def total_length(headers: dict[str, str]) -> int:
    try:
        return int(headers.get("content-length") or 0)
    except ValueError:
        return 0


def fetch_via_warp_bytes(
    url: str,
    timeout: float = 8.0,
    max_bytes: int = DEFAULT_MAX_BYTES,
) -> bytes:
    """Скачивает URL (до max_bytes) через локальный WARP (SOCKS5 usque)."""
    tls, prefetched, total, chunked, _headers = _open_warp_request(url, timeout)
    out = bytearray()

    def feed(chunk: bytes) -> None:
        if not chunk:
            return
        out.extend(chunk)
        if len(out) > max_bytes:
            raise FetchError("ответ больше допустимого размера")

    try:
        if chunked:
            buf = bytearray(prefetched)
            while True:
                while b"\r\n" not in buf:
                    chunk = tls.recv(65536)
                    if not chunk:
                        raise FetchError("оборван chunked-ответ")
                    buf.extend(chunk)
                end = buf.find(b"\r\n")
                size = int(bytes(buf[:end]).split(b";", 1)[0].strip() or b"0", 16)
                del buf[: end + 2]
                if size == 0:
                    break
                while len(buf) < size + 2:
                    chunk = tls.recv(65536)
                    if not chunk:
                        raise FetchError("оборван chunked-ответ")
                    buf.extend(chunk)
                feed(bytes(buf[:size]))
                del buf[: size + 2]
        else:
            feed(prefetched[:total] if total else prefetched)
            remaining = max(0, total - len(prefetched)) if total else max_bytes + 1
            while remaining > 0:
                chunk = tls.recv(min(65536, remaining))
                if not chunk:
                    break
                feed(chunk)
                if total:
                    remaining -= len(chunk)
            if total and len(out) < total:
                raise FetchError(f"скачано только {len(out)} из {total} байт")
    finally:
        try:
            tls.close()
        except OSError:
            pass
    return bytes(out)


def fetch_bytes(
    url: str,
    timeout: float = 8.0,
    max_bytes: int = DEFAULT_MAX_BYTES,
    accept: str = "*/*",
    log: Log = None,
    label: str = "GitHub",
) -> tuple[bytes, str]:
    """Скачивает URL напрямую; при ошибке — через локальный WARP."""
    try:
        return fetch_direct_bytes(url, timeout, max_bytes, accept), "direct"
    except Exception as direct_exc:  # noqa: BLE001
        if log:
            log("DEBUG", f"{label}: прямой запрос не удался ({direct_exc}) — пробую WARP")
        try:
            data = fetch_via_warp_bytes(url, timeout, max_bytes)
        except Exception as warp_exc:  # noqa: BLE001
            raise FetchError(
                f"напрямую: {direct_exc}; через WARP: {warp_exc}"
            ) from warp_exc
        if log:
            log("INFO", f"{label}: загружено через локальный WARP (usque)")
        return data, "warp"


def fetch_text(
    sources: Iterable[str],
    timeout: float = 7.0,
    max_bytes: int = DEFAULT_MAX_BYTES,
    log: Log = None,
    label: str = "GitHub",
    via_warp: bool = True,
) -> tuple[str, str]:
    """Скачивает текст из первого доступного источника (с WARP-запасом)."""
    urls = [str(url) for url in sources]
    errors: list[str] = []
    for url in urls:
        try:
            data = fetch_direct_bytes(url, timeout, max_bytes)
            text = decode_text(data, max_bytes)
            if log:
                log("DEBUG", f"{label}: скачан {url} ({len(text)} байт)")
            return text, url
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{url}: {exc}")
            if log:
                log("DEBUG", f"{label}: источник {url} недоступен ({exc})")
    if via_warp and urls:
        try:
            data = fetch_via_warp_bytes(urls[0], timeout, max_bytes)
            text = decode_text(data, max_bytes)
            if log:
                log("INFO", f"{label}: прямой GitHub недоступен — скачано через WARP")
            return text, urls[0] + " (WARP)"
        except Exception as exc:  # noqa: BLE001
            errors.append(f"WARP: {exc}")
    raise FetchError("не удалось скачать файл: " + "; ".join(errors[:4]))


# ------------------------------------------------------- потоковая загрузка WARP
def download_via_warp(
    url: str,
    destination: Path,
    timeout: float = 20.0,
    progress: Callable[[int, int], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    max_bytes: int = 256 * 1024 * 1024,
) -> None:
    """Скачивает файл (exe/zip) через локальный WARP в destination."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    tls, prefetched, total, chunked, _headers = _open_warp_request(url, timeout)
    received = 0

    def check() -> None:
        if should_cancel is not None and should_cancel():
            raise FetchError("Скачивание отменено")
        if received > max_bytes:
            raise FetchError("файл больше допустимого размера")

    try:
        with destination.open("wb") as handle:
            def write_piece(piece: bytes) -> None:
                nonlocal received
                if not piece:
                    return
                handle.write(piece)
                received += len(piece)
                check()
                if progress is not None:
                    progress(received, total)

            if chunked:
                buf = bytearray(prefetched)
                while True:
                    while b"\r\n" not in buf:
                        chunk = tls.recv(65536)
                        if not chunk:
                            raise FetchError("оборван chunked-ответ")
                        buf.extend(chunk)
                        if len(buf) > 262144:
                            raise FetchError("слишком большая строка chunked")
                    end = buf.find(b"\r\n")
                    size_text = bytes(buf[:end]).split(b";", 1)[0].strip()
                    try:
                        size = int(size_text or b"0", 16)
                    except ValueError as exc:
                        raise FetchError("некорректный chunked-ответ") from exc
                    del buf[: end + 2]
                    if size == 0:
                        break
                    while len(buf) < size + 2:
                        chunk = tls.recv(65536)
                        if not chunk:
                            raise FetchError("оборван chunked-ответ")
                        buf.extend(chunk)
                    write_piece(bytes(buf[:size]))
                    del buf[: size + 2]
            else:
                if prefetched:
                    write_piece(prefetched[:total] if total else prefetched)
                while True:
                    if total and received >= total:
                        break
                    chunk = tls.recv(262144)
                    if not chunk:
                        break
                    write_piece(chunk[: total - received] if total else chunk)
                if total and received < total:
                    raise FetchError(f"скачано только {received} из {total} байт")
            if received <= 0:
                raise FetchError("сервер вернул пустой файл")
    finally:
        try:
            tls.close()
        except OSError:
            pass
