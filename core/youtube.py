"""Реальная диагностика YouTube: страница, превью, видеосерверы, ссылка и медиаданные.

Один раз получаем подписанный URL видеопотока (yt-dlp), затем скачиваем
ограниченный диапазон байт с googlevideo.com. Ошибка yt-dlp не считается
подтверждённой недоступностью видеосервиса (состояние UNKNOWN), а пропущенная
проверка никогда не считается успешной.
"""

from __future__ import annotations

import http.client
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass

from .health import HealthState

VIDEO_URL = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
PAGE_URL = "https://www.youtube.com/"
PREVIEW_URL = "https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg"
REDIRECTOR_HOST = "redirector.googlevideo.com"
CHUNK_SIZE = 128_000        # фоновые проверки: ~128 КБ на стратегию
DEEP_SEGMENT = 96_000       # расширенная диагностика: 3 фрагмента по ~96 КБ
MIN_BYTES = 32_000
CACHE_SECONDS = 3600.0
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_lock = threading.Lock()
_cache: tuple[float, str] = (0.0, "")
_last_error = ""


@dataclass
class MediaCheck:
    ok: bool
    state: str = HealthState.FAILED.value
    ttfb_ms: int | None = None
    avg_ms: int | None = None
    bytes: int = 0
    speed_kbps: float = 0.0
    segments_ok: int = 0
    segments_total: int = 1
    error_code: str = ""
    error: str = ""

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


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


def _classify_exc(exc: Exception) -> tuple[str, str, str]:
    """(state, error_code, detail)."""
    if isinstance(exc, urllib.error.HTTPError):
        code = int(exc.code)
        if code in (403, 410):
            return HealthState.FAILED.value, f"http{code}", f"HTTP {code} (устаревшая ссылка/доступ запрещён)"
        if code == 429:
            return HealthState.FAILED.value, "http429", "HTTP 429 (слишком много запросов)"
        if 500 <= code < 600:
            return HealthState.FAILED.value, "http5xx", f"HTTP {code} (ошибка сервера)"
        return HealthState.FAILED.value, f"http{code}", f"HTTP {code}"
    reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    if isinstance(reason, socket.gaierror):
        return HealthState.FAILED.value, "dns", "DNS не находит видеосервер"
    if isinstance(reason, ssl.SSLError):
        return HealthState.FAILED.value, "tls", f"TLS: {_short_error(reason)}"
    if isinstance(reason, ConnectionResetError) or getattr(reason, "winerror", None) == 10054:
        return HealthState.FAILED.value, "reset", "соединение сброшено (WinError 10054/ConnectionReset)"
    if isinstance(reason, (TimeoutError, socket.timeout)) or "timed out" in str(reason).lower():
        return HealthState.FAILED.value, "timeout", "таймаут"
    return HealthState.FAILED.value, "network", _short_error(reason)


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


def last_url_error() -> str:
    with _lock:
        return _last_error


def _download_segment(
    url: str, start: int, length: int, timeout: float
) -> tuple[int, int | None, int, float]:
    """Скачивает диапазон. Возвращает (state_ok, ttfb_ms, bytes, seconds)."""
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=_ssl_context()),
    )
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Range": f"bytes={start}-{start + length - 1}",
            "Accept-Encoding": "identity",
        },
    )
    started = time.perf_counter()
    with opener.open(request, timeout=timeout) as response:
        ttfb = int((time.perf_counter() - started) * 1000)
        status = int(getattr(response, "status", 200))
        data = response.read(length)
        seconds = time.perf_counter() - started
    ok = status in (200, 206) and len(data) >= MIN_BYTES
    return (1 if ok else 0, ttfb, len(data), seconds)


def check_media(
    timeout: float = 10.0,
    segments: int = 1,
    segment_size: int = CHUNK_SIZE,
) -> MediaCheck:
    """Проверяет фактическую загрузку медиаданных (1 или несколько фрагментов)."""
    segments = max(1, int(segments))
    segment_size = max(MIN_BYTES, min(int(segment_size), 512_000))
    url = prepare(timeout)
    if not url:
        error = _last_error or "URL не получен"
        return MediaCheck(
            ok=False,
            state=HealthState.UNKNOWN.value,
            segments_total=segments,
            error_code="yt-dlp",
            error=f"yt-dlp: {error}",
        )

    refreshed = False
    last = MediaCheck(False, HealthState.FAILED.value, segments_total=segments)
    for segment_index in range(segments):
        start = segment_index * segment_size
        attempt = 0
        while attempt < 2:
            attempt += 1
            try:
                ok_flag, ttfb, received, seconds = _download_segment(
                    url, start, segment_size, timeout
                )
            except urllib.error.HTTPError as exc:
                state, code, detail = _classify_exc(exc)
                if exc.code in (403, 410) and not refreshed:
                    refreshed = True
                    _invalidate()
                    url = prepare(timeout)
                    if not url:
                        # Ссылку не получили — это не подтверждённый сбой сервиса.
                        return MediaCheck(
                            False,
                            HealthState.UNKNOWN.value,
                            segments_ok=segment_index,
                            segments_total=segments,
                            error_code="yt-dlp",
                            error=f"yt-dlp: {_last_error or 'URL не получен'}",
                        )
                    attempt = 0
                    continue
                state = HealthState.DEGRADED.value if segment_index > 0 else state
                last = MediaCheck(
                    False,
                    state,
                    segments_ok=segment_index,
                    segments_total=segments,
                    error_code=code,
                    error=detail,
                )
                return last
            except Exception as exc:  # noqa: BLE001
                state, code, detail = _classify_exc(exc)
                if attempt < 2 and code in ("reset", "timeout", "network"):
                    time.sleep(0.4)
                    continue
                state = HealthState.DEGRADED.value if segment_index > 0 else state
                last = MediaCheck(
                    False,
                    state,
                    segments_ok=segment_index,
                    segments_total=segments,
                    error_code=code,
                    error=detail,
                )
                return last
            # Успешный HTTP-ответ (возможно, неполный).
            speed = (received / 1024.0 / seconds) if seconds > 0 else 0.0
            if not ok_flag:
                last = MediaCheck(
                    False,
                    HealthState.DEGRADED.value if segment_index > 0 else HealthState.FAILED.value,
                    ttfb_ms=ttfb,
                    bytes=received,
                    speed_kbps=round(speed, 1),
                    segments_ok=segment_index,
                    segments_total=segments,
                    error_code="short",
                    error=f"получено только {received} байт",
                )
                return last
            if segment_index == 0:
                last.ttfb_ms = ttfb
                last.avg_ms = ttfb
            last.bytes += received
            last.speed_kbps = round(
                ((last.bytes / 1024.0) / max(seconds, 0.001)) if segment_index == 0 else max(last.speed_kbps, speed),
                1,
            )
            last.segments_ok += 1
            break

    if last.segments_ok >= segments:
        last.ok = True
        last.state = HealthState.HEALTHY.value
        last.error = ""
        last.error_code = ""
    elif last.segments_ok > 0:
        last.ok = False
        last.state = HealthState.DEGRADED.value
        last.error = f"загружено фрагментов: {last.segments_ok}/{segments}"
        last.error_code = "partial"
    else:
        last.ok = False
        last.state = HealthState.FAILED.value
    return last


def check_download(timeout: float = 10.0) -> tuple[bool, int | None, str, int]:
    """Совместимый интерфейс: (ok, ms, error, bytes).

    Пропуск/ошибка yt-dlp возвращает ok=False (не успех) с префиксом
    «пропущено:»; подтверждённая загрузка — ok=True.
    """
    result = check_media(timeout=timeout, segments=1)
    ms = result.avg_ms
    if result.state == HealthState.UNKNOWN.value:
        return False, None, "пропущено: " + result.error, 0
    if result.ok:
        return True, ms, "", result.bytes
    return False, ms, f"{result.error_code}: {result.error}".strip(": "), result.bytes


def _http_small(url: str, timeout: float, limit: int = 65536) -> tuple[bool, int | None, str]:
    started = time.perf_counter()
    request = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "*/*", "Cache-Control": "no-cache"},
    )
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=_ssl_context()),
    )
    try:
        with opener.open(request, timeout=timeout) as response:
            status = int(getattr(response, "status", 200))
            data = response.read(limit)
            ms = int((time.perf_counter() - started) * 1000)
            ok = status < 500 and len(data) > 0
            return ok, ms, "" if ok else f"HTTP {status}"
    except urllib.error.HTTPError as exc:
        if exc.code < 500:
            return True, int((time.perf_counter() - started) * 1000), f"HTTP {exc.code}"
        return False, int((time.perf_counter() - started) * 1000), f"HTTP {exc.code}"
    except Exception as exc:  # noqa: BLE001
        _, code, detail = _classify_exc(exc)
        return False, None, f"{code}: {detail}"


def _video_servers_ok(timeout: float) -> tuple[bool, int | None, str]:
    started = time.perf_counter()
    try:
        context = _ssl_context()
        with socket.create_connection((REDIRECTOR_HOST, 443), timeout=timeout) as sock:
            sock.settimeout(timeout)
            with context.wrap_socket(sock, server_hostname=REDIRECTOR_HOST):
                pass
        return True, int((time.perf_counter() - started) * 1000), ""
    except Exception as exc:  # noqa: BLE001
        _, code, detail = _classify_exc(exc)
        return False, None, f"{code}: {detail}"


def diagnose(timeout: float = 6.0, deep: bool = False) -> dict[str, object]:
    """Полная диагностика YouTube (без вымышленных значений)."""
    from .health import combine

    components: dict[str, dict[str, object]] = {}
    page_ok, page_ms, page_err = _http_small(PAGE_URL, timeout, 32768)
    components["page"] = {
        "state": HealthState.HEALTHY.value if page_ok else HealthState.FAILED.value,
        "ms": page_ms,
        "error": page_err,
        "label": "Основная страница",
    }
    thumb_ok, thumb_ms, thumb_err = _http_small(PREVIEW_URL, timeout, 32768)
    components["preview"] = {
        "state": HealthState.HEALTHY.value if thumb_ok else HealthState.FAILED.value,
        "ms": thumb_ms,
        "error": thumb_err,
        "label": "Превью",
    }
    srv_ok, srv_ms, srv_err = _video_servers_ok(timeout)
    components["servers"] = {
        "state": HealthState.HEALTHY.value if srv_ok else HealthState.FAILED.value,
        "ms": srv_ms,
        "error": srv_err,
        "label": "Видеосерверы (TLS)",
    }
    url = prepare(timeout)
    if url:
        components["stream_url"] = {
            "state": HealthState.HEALTHY.value,
            "ms": None,
            "error": "",
            "label": "Ссылка на видеопоток (yt-dlp)",
        }
        media = check_media(
            timeout=max(timeout, 6.0),
            segments=3 if deep else 1,
            segment_size=DEEP_SEGMENT if deep else CHUNK_SIZE,
        )
        media_dict = media.as_dict()
        media_dict["label"] = "Медиаданные"
        components["media"] = media_dict
    else:
        components["stream_url"] = {
            "state": HealthState.UNKNOWN.value,
            "ms": None,
            "error": _last_error or "yt-dlp не вернул URL",
            "label": "Ссылка на видеопоток (yt-dlp)",
        }
        components["media"] = {
            "state": HealthState.UNKNOWN.value,
            "ms": None,
            "error": "проверка медиа пропущена: нет URL",
            "label": "Медиаданные",
            "bytes": 0,
            "ttfb_ms": None,
            "speed_kbps": 0.0,
            "segments_ok": 0,
            "segments_total": 3 if deep else 1,
        }
    overall = combine([str(item["state"]) for item in components.values()])
    return {
        "state": overall.value,
        "components": components,
        "deep": bool(deep),
        "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "bytes": sum(int(item.get("bytes") or 0) for item in components.values()),
    }
