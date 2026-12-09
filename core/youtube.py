"""Реальная проверка загрузки видео YouTube (через yt-dlp).

Один раз получаем подписанный URL видеопотока, затем для каждой стратегии
скачиваем небольшой диапазон (300 КБ) с googlevideo.com. Это точнее, чем
TLS-рукопожатие: проверяет, что видео действительно отдаётся.
"""

from __future__ import annotations

import ssl
import threading
import time
import urllib.error
import urllib.request

VIDEO_URL = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
CHUNK_SIZE = 300_000
CACHE_SECONDS = 3600.0
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_lock = threading.Lock()
_cache: tuple[float, str] = (0.0, "")
_last_error = ""


def _short_error(exc: Exception) -> str:
    text = (str(exc) or exc.__class__.__name__).replace("\n", " ").strip()
    return text[:180]


def _ssl_context() -> ssl.SSLContext:
    context = ssl.create_default_context()
    try:
        context.set_alpn_protocols(["http/1.1"])
    except NotImplementedError:
        pass
    return context


def _extract_stream_url(timeout: float) -> str:
    try:
        import yt_dlp
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"yt-dlp недоступен: {exc}") from exc

    options = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "cachedir": False,
        "socket_timeout": timeout,
        "format": "bv*[height<=360]/b[height<=360]/b",
    }
    with yt_dlp.YoutubeDL(options) as ydl:
        info = ydl.extract_info(VIDEO_URL, download=False)

    url = info.get("url")
    if not url:
        for fmt in info.get("formats") or []:
            if fmt.get("url") and fmt.get("vcodec") != "none":
                url = fmt["url"]
                break
    if not url:
        raise RuntimeError("yt-dlp не вернул URL видеопотока")
    return url


def prepare(timeout: float = 8.0) -> str:
    """Возвращает URL видеопотока (кэш на час) или пустую строку."""
    global _cache, _last_error
    with _lock:
        cached_at, cached_url = _cache
        if cached_url and time.time() - cached_at < CACHE_SECONDS:
            return cached_url
        try:
            url = _extract_stream_url(timeout)
        except Exception as exc:  # noqa: BLE001
            _last_error = _short_error(exc)
            return ""
        _cache = (time.time(), url)
        _last_error = ""
        return url


def _invalidate() -> None:
    global _cache
    with _lock:
        _cache = (0.0, "")


def check_download(timeout: float = 10.0) -> tuple[bool, int | None, str, int]:
    """Скачивает 300 КБ видео. Возвращает (ok, ms, error, bytes)."""
    url = prepare(timeout)
    if not url:
        # Проверку пропускаем: сама недоступность YouTube ловится другими пробами.
        return True, None, f"пропущено: {_last_error or 'URL не получен'}", 0

    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=_ssl_context()),
    )
    for attempt in (1, 2):
        request = urllib.request.Request(
            url,
            headers={
                "User-Agent": USER_AGENT,
                "Range": f"bytes=0-{CHUNK_SIZE}",
                "Accept-Encoding": "identity",
            },
        )
        started = time.perf_counter()
        try:
            with opener.open(request, timeout=timeout) as response:
                data = response.read(CHUNK_SIZE)
                ms = int((time.perf_counter() - started) * 1000)
            status = int(getattr(response, "status", 200))
            if status in (200, 206) and len(data) >= 50_000:
                return True, ms, "", len(data)
            return False, ms, f"HTTP {status}, получено {len(data)} байт", len(data)
        except urllib.error.HTTPError as exc:
            if exc.code in (403, 410) and attempt == 1:
                _invalidate()
                url = prepare(timeout)
                if not url:
                    return True, None, f"пропущено: {_last_error}", 0
                continue
            return False, int((time.perf_counter() - started) * 1000), f"HTTP {exc.code}", 0
        except Exception as exc:  # noqa: BLE001
            # Один повтор при сетевом сбое (в т.ч. WinError 10054 reset):
            # одиночный сброс не должен помечать стратегию нерабочей.
            if attempt == 1 and isinstance(exc, OSError):
                time.sleep(0.4)
                continue
            return (
                False,
                int((time.perf_counter() - started) * 1000),
                _short_error(exc),
                0,
            )
    return False, None, "не удалось скачать видео", 0
