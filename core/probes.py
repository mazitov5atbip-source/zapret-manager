"""Проверки доступности: базовый интернет и целевые HTTPS-ресурсы."""

from __future__ import annotations

import concurrent.futures
import http.client
import queue
import re
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

from . import discord_diag, health, youtube as youtube_probe
from .health import HealthState

_TARGET_RE = re.compile(r'^\s*([A-Za-z0-9_]+)\s*=\s*"([^"]+)"')
_RESOLVE_LOCK = threading.Lock()
_BASE_CACHE: tuple[float, bool] = (-1e9, False)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

VIDEO_CDN_TAG = "YTCDN:"
VIDEO_DATA_TAG = "YTDATA:"
VIDEO_TAGS = (VIDEO_CDN_TAG, VIDEO_DATA_TAG)

WS_GATEWAY_TAG = "WS:discord-gateway"
DEFAULT_PROBES: tuple[tuple[str, str, str, bool], ...] = (
    # (имя, url, группа, критичный)
    ("Discord API", "https://discord.com/api/v10/gateway", "discord", True),
    ("Discord Gateway", WS_GATEWAY_TAG, "discord", True),
    ("Discord CDN", discord_diag.CDN_IMAGE_URL, "discord", False),
    ("YouTube", "https://www.youtube.com", "youtube", True),
    ("YouTube Images", "https://i.ytimg.com", "youtube", True),
    ("YouTube Video CDN", VIDEO_CDN_TAG, "youtube", True),
    ("YouTube Video Data", VIDEO_DATA_TAG, "youtube", True),
    ("YouTube Short", "https://youtu.be", "youtube", False),
)

# Дополнительные сервисы. Не критичны для запуска (иначе в регионе с полной
# блокировкой сервиса не нашлось бы ни одной «рабочей» стратегии), но входят
# в оценку и показываются в логе/статусе.
EXTRA_PROBES: tuple[tuple[str, str, str, bool], ...] = (
    ("Telegram Web", "https://web.telegram.org", "telegram", False),
    ("Telegram t.me", "https://t.me", "telegram", False),
    ("Telegram API", "https://api.telegram.org", "telegram", False),
    ("WhatsApp Web", "https://web.whatsapp.com", "whatsapp", False),
    ("WhatsApp Media", "https://mmg.whatsapp.net/", "whatsapp", False),
    ("WhatsApp Static", "https://static.whatsapp.net/", "whatsapp", False),
    ("Instagram", "https://www.instagram.com", "instagram", False),
    ("Instagram CDN", "https://scontent.cdninstagram.com", "instagram", False),
)

# Десктопный Telegram (MTProto) ходит напрямую на IP дата-центров, а не через
# веб-домены из hosts. Проверяем TCP до известных DC: если недоступны — нужен
# VPN или MTProto/SOCKS-прокси, даже когда веб-версия открывается.
MTPROTO_TAG = "TCP:telegram-dcs"
MTPROTO_DC_ENDPOINTS: tuple[str, ...] = (
    "149.154.167.50",
    "149.154.167.51",
    "149.154.175.50",
    "91.108.56.130",
    "91.108.56.149",
)

SERVICE_LABELS = {
    "telegram": "Telegram Web",
    "telegram_mtproto": "Telegram MTProto",
    "whatsapp": "WhatsApp",
    "instagram": "Instagram",
}

_SSL_CONTEXT: ssl.SSLContext | None = None
_SSL_LOCK = threading.Lock()


@dataclass
class ProbeSpec:
    name: str
    url: str
    group: str
    critical: bool


@dataclass
class ProbeResult:
    name: str
    url: str
    group: str
    critical: bool
    ok: bool
    ms: int | None = None
    status: int | None = None
    error: str = ""
    state: str = ""
    error_code: str = ""
    bytes: int = 0
    ttfb_ms: int | None = None
    speed_kbps: float = 0.0

    def __post_init__(self) -> None:
        if not self.state:
            self.state = HealthState.HEALTHY.value if self.ok else HealthState.FAILED.value

    @property
    def applicable(self) -> bool:
        return self.state not in (HealthState.UNKNOWN.value, HealthState.CHECKING.value)


@dataclass
class Report:
    results: list[ProbeResult] = field(default_factory=list)
    base_ok: bool = True

    @property
    def total(self) -> int:
        return len(self.results)

    @property
    def known(self) -> list[ProbeResult]:
        return [item for item in self.results if item.applicable]

    @property
    def succeeded(self) -> int:
        return sum(
            1
            for item in self.known
            if item.ok and item.state in (HealthState.HEALTHY.value, HealthState.DEGRADED.value)
        )

    @property
    def success_rate(self) -> float:
        known = self.known
        return (self.succeeded / len(known)) if known else 0.0

    @property
    def latencies(self) -> list[int]:
        return [
            item.ms
            for item in self.results
            if item.ok and item.state == HealthState.HEALTHY.value and item.ms is not None
        ]

    @property
    def avg_ms(self) -> int | None:
        values = self.latencies
        return int(sum(values) / len(values)) if values else None

    @property
    def critical_ok(self) -> bool:
        critical = [item for item in self.results if item.critical]
        failed = [item for item in critical if item.state == HealthState.FAILED.value]
        if failed:
            return False
        if not any(item.applicable for item in critical):
            return False
        return all(
            item.ok
            for item in critical
            if item.applicable and item.state != HealthState.DEGRADED.value
        )

    def group_ok(self, group: str) -> bool:
        items = [item for item in self.results if item.group == group]
        return bool(items) and any(item.ok for item in items)

    def group_state(self, group: str) -> HealthState:
        items = [item for item in self.results if item.group == group]
        if not items:
            return HealthState.UNKNOWN
        if any(item.state == HealthState.CHECKING.value for item in items) and not any(
            item.state in (HealthState.HEALTHY.value, HealthState.DEGRADED.value, HealthState.FAILED.value)
            for item in items
        ):
            return HealthState.CHECKING
        return health.combine([item.state for item in items])

    @property
    def score(self) -> int:
        avg = self.avg_ms or 0
        raw = self.success_rate * 1000 - min(avg, 3000) * 0.25
        return max(0, int(round(raw)))

    def ok(self, min_rate: float = 0.6) -> bool:
        known = self.known
        if not known:
            return False
        # Пропущенная критичная проверка — не успех, но ошибка вспомогательного
        # определения ссылки/CDN (yt-dlp) не должна валить рабочую стратегию:
        # такие UNKNOWN исключаются из знаменателя и не запускают перебор.
        video_meta = ("YouTube Video CDN", "YouTube Video Data")
        if any(
            item.critical
            and item.state == HealthState.UNKNOWN.value
            and item.name not in video_meta
            for item in self.results
        ):
            return False
        return self.critical_ok and self.success_rate >= min_rate

    def failures(self) -> list[ProbeResult]:
        return [
            item
            for item in self.results
            if not item.ok and item.state != HealthState.UNKNOWN.value
        ]

    def missing_services(self) -> list[str]:
        """Сервисы, у которых есть подтверждённый сбой (UNKNOWN не считается сбоем)."""
        missing: list[str] = []
        for group, label in SERVICE_LABELS.items():
            items = [item for item in self.results if item.group == group]
            if not items:
                continue
            states = {item.state for item in items}
            if any(s in (HealthState.HEALTHY.value, HealthState.DEGRADED.value, HealthState.CHECKING.value) for s in states):
                continue
            if HealthState.FAILED.value in states:
                missing.append(label)
        return missing

    def summary(self) -> str:
        rate = int(round(self.success_rate * 100))
        avg = f", {self.avg_ms} мс" if self.avg_ms is not None else ""
        unknown = sum(1 for item in self.results if item.state == HealthState.UNKNOWN.value)
        extra = f", неизвестно: {unknown}" if unknown else ""
        return f"{rate}% ({self.succeeded}/{len(self.known)}){avg}{extra}"


_VIDEO_HOST_CACHE: dict[str, float | str] = {"at": 0.0, "host": ""}
_VIDEO_LOCK = threading.Lock()
_VIDEO_HOST_ERROR = ""


def _youtube_cdn_host(timeout: float) -> str:
    """Имя CDN-хоста googlevideo из страницы видео (кэшируется на час)."""
    global _VIDEO_HOST_ERROR
    with _VIDEO_LOCK:
        host = str(_VIDEO_HOST_CACHE["host"])
        cached_at = float(_VIDEO_HOST_CACHE["at"])
    if host and time.time() - cached_at < 3600:
        return host

    request = urllib.request.Request(
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        headers={
            "User-Agent": USER_AGENT,
            "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
            "Accept": "text/html,application/xhtml+xml",
        },
    )
    try:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPSHandler(context=_ssl_context()),
        )
        with opener.open(request, timeout=max(timeout, 6.0)) as response:
            page = response.read(2_000_000)
        text = page.decode("utf-8", errors="replace")
        match = re.search(r"(rr[0-9a-z-]+\.googlevideo\.com)", text)
        if match:
            found = match.group(1)
            with _VIDEO_LOCK:
                _VIDEO_HOST_CACHE["host"] = found
                _VIDEO_HOST_CACHE["at"] = time.time()
            _VIDEO_HOST_ERROR = ""
            return found
        _VIDEO_HOST_ERROR = f"CDN-хост не найден в странице ({len(page)} байт)"
    except Exception as exc:  # noqa: BLE001
        _VIDEO_HOST_ERROR = _short_error(exc)

    with _VIDEO_LOCK:
        return str(_VIDEO_HOST_CACHE["host"])


def _video_cdn_probe(timeout: float) -> ProbeResult:
    """TLS-проверка видео-CDN googlevideo: именно её режет провайдер."""
    started = time.perf_counter()
    host = _youtube_cdn_host(timeout)
    if not host:
        reason = _VIDEO_HOST_ERROR or "неизвестная ошибка"
        # Пропуск проверки — не успех и не подтверждённый сбой.
        return ProbeResult(
            name="YouTube Video CDN",
            url=VIDEO_CDN_TAG,
            group="youtube",
            critical=True,
            ok=False,
            state=HealthState.UNKNOWN.value,
            error=f"CDN не определён ({reason}) — проверка пропущена",
        )
    url = f"https://{host}/"
    last_error: Exception | None = None
    for attempt in (1, 2):
        try:
            connection = http.client.HTTPSConnection(
                host, 443, timeout=timeout, context=_ssl_context()
            )
            try:
                connection.connect()
            finally:
                connection.close()
            elapsed = int((time.perf_counter() - started) * 1000)
            return ProbeResult(
                name="YouTube Video CDN",
                url=url,
                group="youtube",
                critical=True,
                ok=True,
                ms=elapsed,
            )
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            if attempt == 1:
                time.sleep(0.4)
    elapsed = int((time.perf_counter() - started) * 1000)
    detail = _short_error(last_error) if last_error else "неизвестная ошибка"
    code = ""
    if last_error is not None:
        _, code, _ = youtube_probe._classify_exc(last_error)
    return ProbeResult(
        name="YouTube Video CDN",
        url=url,
        group="youtube",
        critical=True,
        ok=False,
        ms=elapsed,
        error=detail,
        error_code=code,
    )


def _video_data_probe(timeout: float) -> ProbeResult:
    """Фактическая загрузка фрагмента видео через youtube.check_media."""
    media = youtube_probe.check_media(timeout=max(timeout, 6.0), segments=1)
    state = media.state
    if state == HealthState.HEALTHY.value:
        return ProbeResult(
            name="YouTube Video Data",
            url=VIDEO_DATA_TAG,
            group="youtube",
            critical=True,
            ok=True,
            ms=media.avg_ms,
            state=state,
            bytes=media.bytes,
            ttfb_ms=media.ttfb_ms,
            speed_kbps=media.speed_kbps,
            error="",
        )
    if state == HealthState.UNKNOWN.value:
        return ProbeResult(
            name="YouTube Video Data",
            url=VIDEO_DATA_TAG,
            group="youtube",
            critical=True,
            ok=False,
            state=state,
            error_code=media.error_code or "yt-dlp",
            error=media.error or "проверка пропущена (URL не получен)",
        )
    return ProbeResult(
        name="YouTube Video Data",
        url=VIDEO_DATA_TAG,
        group="youtube",
        critical=True,
        ok=False,
        ms=media.avg_ms,
        state=state,
        error_code=media.error_code,
        bytes=media.bytes,
        ttfb_ms=media.ttfb_ms,
        speed_kbps=media.speed_kbps,
        error=media.error or media.error_code or "ошибка загрузки",
    )


def _ssl_context() -> ssl.SSLContext:
    global _SSL_CONTEXT
    with _SSL_LOCK:
        if _SSL_CONTEXT is None:
            context = ssl.create_default_context()
            try:
                context.set_alpn_protocols(["http/1.1"])
            except NotImplementedError:
                pass
            _SSL_CONTEXT = context
        return _SSL_CONTEXT


def _http_probe(spec: ProbeSpec, timeout: float) -> ProbeResult:
    request = urllib.request.Request(
        spec.url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "*/*",
            "Accept-Language": "en-US,en;q=0.9",
            "Cache-Control": "no-cache",
            "Connection": "close",
        },
    )
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=_ssl_context()),
    )
    started = time.perf_counter()
    try:
        with opener.open(request, timeout=timeout) as response:
            status = int(getattr(response, "status", 200))
            response.read(256)
        elapsed = int((time.perf_counter() - started) * 1000)
        return ProbeResult(
            name=spec.name,
            url=spec.url,
            group=spec.group,
            critical=spec.critical,
            ok=status < 500,
            ms=elapsed,
            status=status,
        )
    except urllib.error.HTTPError as exc:
        elapsed = int((time.perf_counter() - started) * 1000)
        # TLS/HTTP-обмен состоялся: для DPI-проверки это успех.
        return ProbeResult(
            name=spec.name,
            url=spec.url,
            group=spec.group,
            critical=spec.critical,
            ok=int(exc.code) < 500,
            ms=elapsed,
            status=int(exc.code),
            error=f"HTTP {exc.code}",
        )
    except Exception as exc:  # noqa: BLE001 — сеть полна сюрпризов
        return ProbeResult(
            name=spec.name,
            url=spec.url,
            group=spec.group,
            critical=spec.critical,
            ok=False,
            error=_short_error(exc),
        )


def _short_error(exc: Exception) -> str:
    text = str(exc) or exc.__class__.__name__
    text = text.replace("\n", " ").strip()
    return text[:160]


def _tcp_probe(name: str, host: str, ports: Iterable[int], timeout: float) -> ProbeResult:
    last_error = ""
    started = time.perf_counter()
    for port in ports:
        try:
            with socket.create_connection((host, port), timeout=timeout):
                elapsed = int((time.perf_counter() - started) * 1000)
                return ProbeResult(
                    name=name,
                    url=f"tcp://{host}:{port}",
                    group="ping",
                    critical=False,
                    ok=True,
                    ms=elapsed,
                )
        except Exception as exc:  # noqa: BLE001
            last_error = _short_error(exc)
    return ProbeResult(
        name=name,
        url=f"tcp://{host}",
        group="ping",
        critical=False,
        ok=False,
        error=last_error,
    )


def _tcp_hosts_probe(
    spec: ProbeSpec, hosts: Iterable[str], port: int, timeout: float
) -> ProbeResult:
    """Параллельная TCP-проверка списка хостов (например, DC Telegram MTProto)."""
    started = time.perf_counter()
    output: queue.Queue[bool] = queue.Queue()

    def worker(host: str) -> None:
        try:
            with socket.create_connection((host, port), timeout=timeout):
                output.put(True)
        except OSError:
            pass

    for host in hosts:
        threading.Thread(target=worker, args=(host,), daemon=True).start()
    deadline = time.monotonic() + timeout + 0.5
    while time.monotonic() < deadline:
        try:
            if output.get(timeout=0.15):
                elapsed = int((time.perf_counter() - started) * 1000)
                return ProbeResult(
                    name=spec.name,
                    url=spec.url,
                    group=spec.group,
                    critical=spec.critical,
                    ok=True,
                    ms=elapsed,
                )
        except queue.Empty:
            continue
    return ProbeResult(
        name=spec.name,
        url=spec.url,
        group=spec.group,
        critical=spec.critical,
        ok=False,
        error="DC Telegram недоступны по TCP — нужен VPN или MTProto/SOCKS-прокси",
    )


def parse_targets(path: Path) -> list[ProbeSpec]:
    """Читает utils/targets.txt: Key = "https://..." или Key = "PING:1.2.3.4"."""
    specs: list[ProbeSpec] = []
    if not path.is_file():
        return specs
    try:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return specs
    for line in text.splitlines():
        match = _TARGET_RE.match(line)
        if not match:
            continue
        name, value = match.group(1), match.group(2).strip()
        if value.upper().startswith("PING:"):
            host = value.split(":", 1)[1].strip()
            if host:
                specs.append(ProbeSpec(name=name, url=f"PING:{host}", group="ping", critical=False))
        elif value.lower().startswith(("http://", "https://")):
            specs.append(ProbeSpec(name=name, url=value, group="target", critical=False))
    return specs


def build_probe_list(root: Path | None, include_extra: bool = True) -> list[ProbeSpec]:
    specs = [ProbeSpec(name, url, group, critical) for name, url, group, critical in DEFAULT_PROBES]
    if include_extra:
        specs += [
            ProbeSpec(name, url, group, critical)
            for name, url, group, critical in EXTRA_PROBES
        ]
        specs.append(
            ProbeSpec("Telegram MTProto", MTPROTO_TAG, "telegram_mtproto", False)
        )
    if root is not None:
        seen = {spec.url.rstrip("/").lower() for spec in specs}
        for extra in parse_targets(root / "utils" / "targets.txt"):
            key = extra.url.rstrip("/").lower()
            if key in seen:
                continue
            seen.add(key)
            specs.append(extra)
    return specs


def parse_server_address(
    value: str, default_port: int = 25565
) -> tuple[str, int] | None:
    """Разбирает 'host', 'host:port' или '[ipv6]:port'."""
    text = value.strip()
    if not text:
        return None
    if text.startswith("["):
        end = text.find("]")
        if end < 0:
            return None
        host = text[1:end]
        rest = text[end + 1 :]
        if rest.startswith(":") and rest[1:].isdigit():
            return host, int(rest[1:])
        return host, default_port
    if text.count(":") == 1:
        host, port_text = text.rsplit(":", 1)
        if host and port_text.isdigit():
            return host, int(port_text)
    if text.isdigit():
        return "127.0.0.1", int(text)
    return text, default_port


def check_game_server(
    address: str, timeout: float = 5.0
) -> tuple[bool, float | None, str]:
    """TCP-проверка игрового сервера (Minecraft и т.п.)."""
    parsed = parse_server_address(address)
    if parsed is None:
        return False, None, "адрес не задан"
    host, port = parsed
    started = time.perf_counter()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            elapsed = (time.perf_counter() - started) * 1000
            return True, elapsed, ""
    except OSError as exc:
        return False, None, str(exc)


def _classify_site_error(exc: Exception) -> tuple[str, str]:
    """Категория и понятное описание ошибки проверки сайта."""
    reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    if isinstance(reason, socket.gaierror):
        return "dns", "DNS не находит домен (проверьте имя или DNS)"
    if isinstance(reason, ssl.SSLError):
        return "tls", "ошибка TLS/сертификата"
    if isinstance(reason, ConnectionRefusedError):
        return "refused", "порт закрыт — сайт не отвечает на 80/443"
    if isinstance(reason, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
        return "reset", "соединение сброшено (похоже на DPI-блок)"
    if isinstance(reason, (TimeoutError, socket.timeout)) or "timed out" in str(reason).lower():
        return "timeout", "таймаут (возможен DPI-блок или сайт не отвечает)"
    detail = str(reason).replace("\n", " ").strip()[:120] or type(reason).__name__
    return "network", detail


def check_site(
    domain: str, timeout: float = 6.0, attempts: int = 2
) -> tuple[bool, float | None, str, str]:
    """HTTP/HTTPS-проверка сайта из «Мои адреса» с ретраем.

    Возвращает (ok, ms, detail, category), где category:
    ok | dns | timeout | reset | tls | refused | http | network | other.
    """
    host = str(domain or "").strip()
    if not host:
        return False, None, "пустой адрес", "other"
    attempts = max(1, int(attempts))
    last_ok = False
    last_ms: float | None = None
    last_detail = "нет ответа"
    last_category = "other"
    for scheme in ("https", "http"):
        tries = attempts if scheme == "https" else 1
        for attempt in range(tries):
            url = f"{scheme}://{host}/"
            started = time.perf_counter()
            request = urllib.request.Request(
                url,
                headers={"User-Agent": USER_AGENT, "Accept": "*/*"},
            )
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({}),
                urllib.request.HTTPSHandler(context=_ssl_context()),
            )
            try:
                with opener.open(request, timeout=timeout) as response:
                    elapsed = (time.perf_counter() - started) * 1000
                    return True, elapsed, f"HTTP {response.status}", "ok"
            except urllib.error.HTTPError as exc:
                elapsed = (time.perf_counter() - started) * 1000
                if exc.code < 500:
                    # Сервер ответил (в т.ч. 401/403/404) — сайт живой.
                    return True, elapsed, f"HTTP {exc.code}", "ok"
                last_ok = False
                last_ms = None
                last_detail = f"сайт ответил HTTP {exc.code} (ошибка сервера)"
                last_category = "http"
            except Exception as exc:  # noqa: BLE001
                last_ok = False
                last_ms = None
                last_category, last_detail = _classify_site_error(exc)
            if last_category == "dns":
                return False, None, last_detail, last_category
            if attempt + 1 < tries:
                time.sleep(0.35)
        # Если HTTPS дважды упал по таймауту/сбросу, HTTP обычно так же
        # заблокирован — не тратим ещё один таймаут.
        if scheme == "https" and last_category in ("timeout", "reset"):
            break
    return last_ok, last_ms, last_detail, last_category


def reset_base_cache() -> None:
    global _BASE_CACHE
    with _RESOLVE_LOCK:
        _BASE_CACHE = (-1e9, False)


def base_internet_ok(timeout: float = 2.0, cache_seconds: float = 4.0) -> bool:
    """Проверка наличия интернета по TCP до публичных DNS (не ICMP)."""
    global _BASE_CACHE
    now = time.monotonic()
    with _RESOLVE_LOCK:
        cached_at, cached_value = _BASE_CACHE
    if now - cached_at < cache_seconds:
        return cached_value

    endpoints = [
        ("1.1.1.1", 443),
        ("8.8.8.8", 443),
        ("77.88.8.8", 443),
        ("9.9.9.9", 443),
        ("8.8.8.8", 53),
        ("ya.ru", 443),
    ]
    result: queue.Queue[bool] = queue.Queue()

    def worker(host: str, port: int) -> None:
        try:
            with socket.create_connection((host, port), timeout=timeout):
                result.put(True)
        except OSError:
            pass

    threads = [
        threading.Thread(target=worker, args=item, daemon=True) for item in endpoints
    ]
    for thread in threads:
        thread.start()
    deadline = time.monotonic() + timeout + 0.5
    value = False
    while time.monotonic() < deadline:
        try:
            if result.get(timeout=0.2):
                value = True
                break
        except queue.Empty:
            continue
    with _RESOLVE_LOCK:
        _BASE_CACHE = (now, value)
    return value


def _run_parallel(
    specs: list[ProbeSpec],
    timeout: float,
    runner: Callable[[ProbeSpec, float], ProbeResult],
) -> list[ProbeResult]:
    """Параллельный запуск проб в ограниченном пуле потоков (не более 12)."""
    if not specs:
        return []
    workers = min(12, len(specs))
    executor = concurrent.futures.ThreadPoolExecutor(
        max_workers=workers, thread_name_prefix="zm-probe"
    )
    futures: dict[concurrent.futures.Future[ProbeResult], int] = {}
    for index, spec in enumerate(specs):
        try:
            futures[executor.submit(runner, spec, timeout)] = index
        except RuntimeError:
            pass

    def _safe(index: int, spec: ProbeSpec, result: ProbeResult | None, error: str = "") -> ProbeResult:
        if result is not None:
            return result
        return ProbeResult(
            name=spec.name,
            url=spec.url,
            group=spec.group,
            critical=spec.critical,
            ok=False,
            error=error or "ошибка проверки",
        )

    results: dict[int, ProbeResult] = {}
    deadline = timeout * 1.6 + 1.0
    done, pending = concurrent.futures.wait(futures, timeout=deadline)
    for future in done:
        index = futures[future]
        spec = specs[index]
        try:
            results[index] = future.result()
        except Exception as exc:  # noqa: BLE001
            results[index] = _safe(index, spec, None, _short_error(exc))
    for future in pending:
        index = futures[future]
        spec = specs[index]
        future.cancel()
        results[index] = _safe(index, spec, None, "таймаут проверки")
    executor.shutdown(wait=False, cancel_futures=True)
    return [results.get(index, _safe(index, specs[index], None, "проверка не выполнена")) for index in range(len(specs))]


def check_targets(
    root: Path | None,
    timeout: float = 4.0,
    full: bool = True,
    include_extra: bool = True,
) -> Report:
    """Проверяет цели. full=False — только критичные (Discord API + YouTube)."""
    specs = build_probe_list(root, include_extra=include_extra)
    if not full:
        # Быстрая проверка: только Discord/YouTube без тяжёлых проверок видео.
        specs = [
            spec
            for spec in specs
            if spec.critical and spec.url not in VIDEO_TAGS
        ]
    if not specs:
        return Report(results=[], base_ok=False)

    if full:
        # Получаем URL видео один раз до параллельных проб (кэшируется на час).
        youtube_probe.prepare(max(timeout, 6.0))

    def runner(spec: ProbeSpec, seconds: float) -> ProbeResult:
        if spec.url == VIDEO_CDN_TAG:
            return _video_cdn_probe(seconds)
        if spec.url == VIDEO_DATA_TAG:
            return _video_data_probe(seconds)
        if spec.url == WS_GATEWAY_TAG:
            result = discord_diag.check_gateway_ws(seconds)
            return ProbeResult(
                name=spec.name,
                url=spec.url,
                group=spec.group,
                critical=spec.critical,
                ok=result["state"] == HealthState.HEALTHY.value,
                ms=result.get("ms"),
                state=str(result["state"]),
                error=str(result.get("error") or result.get("detail") or ""),
            )
        if spec.url.upper().startswith("PING:"):
            host = spec.url.split(":", 1)[1]
            return _tcp_probe(spec.name, host, (443, 80, 53), seconds)
        if spec.url == MTPROTO_TAG:
            return _tcp_hosts_probe(spec, MTPROTO_DC_ENDPOINTS, 443, seconds)
        return _http_probe(spec, seconds)

    results = _run_parallel(specs, timeout, runner)
    # Повторяем неудачные пробы в любом режиме: одиночный сетевой сбой
    # (reset/таймаут рукопожатия) не должен «вали́ть» рабочую стратегию.
    labels = {(spec.name, spec.url) for spec in specs}
    failed = [
        spec
        for spec, result in zip(specs, results)
        if not result.ok
        and spec.url not in VIDEO_TAGS
        and result.state != HealthState.UNKNOWN.value
    ]
    if failed:
        retried = _run_parallel(failed, timeout, runner)
        index = {(spec.name, spec.url): position for position, spec in enumerate(specs)}
        for spec, result in zip(failed, retried):
            if result.ok and (spec.name, spec.url) in labels:
                results[index[(spec.name, spec.url)]] = result
    return Report(results=results, base_ok=True)
