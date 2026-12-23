"""GearUP Booster — оболочка: статус, установка официального клиента, запуск.

GearUP Booster — закрытый игровой ускоритель (https://www.gearupbooster.com/ru/):
снижает пинг и потери пакетов, направляя трафик игры через собственные серверы
GearUP. Приложение не может управлять его акселерацией, поэтому работает
оболочкой: находит установленный GearUP, скачивает официальный установщик
(только с доменов gearupbooster.com / gearupportal.com), запускает установку
и потом открывает установленный клиент.

Если прямой доступ к серверу загрузки заблокирован провайдером, скачивание
автоматически пробует локальный SOCKS5 WARP (usque), который используется
в разделе «YouTube через WARP».
"""

from __future__ import annotations

import ctypes
import hashlib
import os
import re
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request
from ctypes import wintypes
from pathlib import Path
from typing import Callable
from urllib.parse import urljoin, urlsplit

SITE_URL = "https://www.gearupbooster.com/ru/"
DOWNLOAD_HOST = "https://download.booster.gearupportal.com"
AK_DOWNLOAD_HOST = "https://ak-download.booster.gearupportal.com"
DEFAULT_BUILD = "9285"
DEFAULT_VERSION = "3.11.0"
FALLBACK_URL = (
    f"{DOWNLOAD_HOST}/{DEFAULT_BUILD}/GearUP-{DEFAULT_VERSION}-win.exe"
    f"?name=GearUP-{DEFAULT_VERSION}-win.exe"
)
AK_FALLBACK_URL = (
    f"{AK_DOWNLOAD_HOST}/{DEFAULT_BUILD}/GearUP-{DEFAULT_VERSION}-win.exe"
    f"?name=GearUP-{DEFAULT_VERSION}-win.exe"
)
HOSTS_PATH = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "drivers" / "etc" / "hosts"
HOSTS_BEGIN = "# ZapretManager GearUP Booster begin"
HOSTS_END = "# ZapretManager GearUP Booster end"

# Стабильные IP для доменов GearUP. Локальный DNS провайдера отдаёт недоступные
# Akamai-адреса (23.215.x / 23.53.x / 2.16.x) и TLS до них зависает. Адреса
# 164.215.74.x (ближайший PoP, их отдаёт AdGuard DNS) и 104.16/104.18 (Cloudflare)
# проверены с этого региона: 8 из 8 успешных TLS+HTTP-подключений к каждому.
DNS_OVERRIDES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("service.booster.gearupportal.com", ("164.215.74.10", "164.215.74.17", "104.16.159.112")),
    ("win.booster.gearupportal.com", ("164.215.74.40", "164.215.74.18", "104.16.160.112")),
    ("activity.booster.gearupportal.com", ("164.215.74.26", "164.215.74.16", "104.16.159.112")),
    ("event.sc.gearupportal.com", ("164.215.74.26", "164.215.74.17", "104.18.50.182")),
    ("www.gearupbooster.com", ("104.18.54.216", "104.18.48.78")),
    # Апекс нужен для проверки «Сайт gearupbooster.com» и переходов с www.
    ("gearupbooster.com", ("34.36.74.73",)),
    ("ak-download.booster.gearupportal.com", ("164.215.74.16", "164.215.74.32")),
    ("download.booster.gearupportal.com", ("164.215.74.25", "164.215.74.27")),
    ("update.booster.gearupportal.com", ("164.215.74.27", "164.215.74.35")),
    ("res.booster.gearupportal.com", ("164.215.74.16", "164.215.74.26")),
    ("log.booster.gearupportal.com", ("164.215.74.10", "164.215.74.33")),
    ("tglg.booster.gearupportal.com", ("34.102.154.42",)),
    ("sentry.guinfra.com", ("34.117.186.195",)),
    ("fcount-api.app.guinfra.com", ("212.188.39.16", "212.188.39.26")),
)
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
UNINSTALL_KEY = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\GearUPBooster"
CREATE_NO_WINDOW = 0x08000000
MIN_INSTALLER_SIZE = 20_000_000

# Домены GearUP, которые не должны попадать в обход zapret: они работают через
# стабильные адреса в hosts, а Fake TLS/desync может ломать их TLS.
GEARUP_DOMAIN_SUFFIXES: tuple[str, ...] = (
    "gearupbooster.com",
    "gearupportal.com",
    "guinfra.com",
)
# Сетевые драйверы/службы GearUP (WFP, TAP, WinTun, фильтр пакетов).
GEARUP_DRIVER_NAMES: frozenset[str] = frozenset(
    {
        "gunetfilter",
        "hostpacket",
        "lanplaywfp",
        "nwwfp",
        "nw_tap_0909",
        "nw_tap_0921",
        "08x",
    }
)
_GEARUP_DRIVER_FILES: tuple[str, ...] = (
    "gunetfilter.sys",
    "hostpacket.sys",
    "lanplaywfp.sys",
    "nwwfp.sys",
    "nw_tap_0909.sys",
    "nw_tap_0921.sys",
    "08x.sys",
    "tap0901.sys",
    "wintun.sys",
    "wintun-amd64.sys",
)

_EXE_NAMES = ("launcher.exe", "gearup_booster.exe")


def is_gearup_domain(domain: str) -> bool:
    """True, если домен относится к GearUP (его нельзя добавлять в обход)."""
    value = str(domain or "").strip().lower().lstrip("^!").rstrip(".")
    if not value:
        return False
    return any(
        value == suffix or value.endswith("." + suffix)
        for suffix in GEARUP_DOMAIN_SUFFIXES
    )


class GearUpError(RuntimeError):
    pass


def _opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def tools_dir() -> Path:
    from . import paths

    return paths.data_dir() / "tools"


def managed_dir() -> Path:
    """Папка, куда оболочка ставит GearUP (если он ещё не установлен)."""
    return tools_dir() / "GearUPBooster"


# --------------------------------------------------------------- detection


def _read_uninstall_info() -> dict[str, str]:
    """Читает ключ Uninstall\\GearUPBooster (HKLM/HKCU, 64/32-битные представления)."""
    try:
        import winreg
    except ImportError:
        return {}
    found: dict[str, str] = {}
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(hive, UNINSTALL_KEY, 0, winreg.KEY_READ | view) as key:
                    index = 0
                    while True:
                        try:
                            name, value, _kind = winreg.EnumValue(key, index)
                        except OSError:
                            break
                        if isinstance(value, str) and name not in found:
                            found[name] = value
                        index += 1
            except OSError:
                continue
    return found


def _candidate_dirs() -> list[Path]:
    dirs: list[Path] = []
    info = _read_uninstall_info()
    install_dir = info.get("InstallDir", "").strip()
    if install_dir:
        dirs.append(Path(install_dir))
    icon = info.get("DisplayIcon", "").strip().strip('"')
    if icon:
        icon_path = Path(icon.split(",")[0].strip().strip('"'))
        if icon_path.suffix.lower() == ".exe":
            dirs.append(icon_path.parent)
        else:
            dirs.append(icon_path)
    dirs.append(managed_dir())
    env_bases: list[Path] = []
    for env_name in ("ProgramFiles", "ProgramFiles(x86)", "ProgramData"):
        value = os.environ.get(env_name)
        if value:
            env_bases.append(Path(value))
    local = os.environ.get("LOCALAPPDATA")
    if local:
        env_bases.append(Path(local) / "Programs")
        env_bases.append(Path(local))
    for base in env_bases:
        for name in ("GearUPBooster", "GearUP", "GearUP Booster"):
            dirs.append(base / name)
    # убираем дубли, сохраняя порядок
    seen: set[str] = set()
    unique: list[Path] = []
    for path in dirs:
        key = str(path).lower()
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return unique


def find_executable() -> Path | None:
    """Ищет launcher.exe / gearup_booster.exe установленного GearUP."""
    for directory in _candidate_dirs():
        for name in _EXE_NAMES:
            candidate = directory / name
            if candidate.is_file():
                return candidate
    info = _read_uninstall_info()
    icon = info.get("DisplayIcon", "").strip().strip('"')
    if icon:
        first = icon.split(",")[0].strip().strip('"')
        if first:
            candidate = Path(first)
            if candidate.suffix.lower() == ".exe" and candidate.is_file():
                return candidate
    return None


def is_installed() -> bool:
    return find_executable() is not None


def _file_version(path: Path) -> str:
    """Версия exe из PE-ресурса (для GearUP 3.11+, где нет DisplayVersion в реестре)."""
    try:
        version = ctypes.windll.version
        size = version.GetFileVersionInfoSizeW(str(path), None)
        if not size:
            return ""
        buf = ctypes.create_string_buffer(size)
        if not version.GetFileVersionInfoW(str(path), 0, size, buf):
            return ""
        ptr = ctypes.c_void_p()
        length = wintypes.UINT()
        if not version.VerQueryValueW(buf, "\\", ctypes.byref(ptr), ctypes.byref(length)):
            return ""
        if length.value < 16 or not ptr.value:
            return ""
        data = ctypes.string_at(ptr.value, 16)
        _sig, _sv, fv_ms, fv_ls = struct.unpack("<IIII", data)
        major = (fv_ms >> 16) & 0xFFFF
        minor = fv_ms & 0xFFFF
        build = (fv_ls >> 16) & 0xFFFF
        rev = fv_ls & 0xFFFF
        if major == 0:
            return ""
        return f"{major}.{minor}.{build}.{rev}"
    except Exception:  # noqa: BLE001
        return ""


def installed_version() -> str:
    info = _read_uninstall_info()
    version = info.get("DisplayVersion", "").strip()
    if version:
        return version
    executable = find_executable()
    if executable is None:
        return ""
    for path in (executable, executable.parent / "9285" / "gearup_booster.exe"):
        file_version = _file_version(path) if path.is_file() else ""
        if file_version:
            return file_version
    version_file = executable.parent / "version.txt"
    try:
        return version_file.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


# ----------------------------------------------------------- hosts / DNS


def build_hosts_block() -> str:
    lines = [HOSTS_BEGIN]
    for host, ips in DNS_OVERRIDES:
        for ip in ips:
            lines.append(f"{ip} {host}")
    lines.append(HOSTS_END)
    return "\n".join(lines)


def apply_dns_overrides(log: Callable[[str, str], None] | None = None) -> bool:
    """Прописывает стабильные адреса GearUP в hosts (идемпотентно).

    Локальный DNS в РФ отдаёт для доменов GearUP недоступные Akamai-адреса;
    Cloudflare-адреса из DNS_OVERRIDES отвечают стабильно. Требуются права
    администратора (приложение запускается с UAC-манифестом).
    """
    if os.name != "nt":
        return False
    try:
        existing_raw = HOSTS_PATH.read_bytes()
    except OSError:
        existing_raw = b""
    # surrogateescape сохраняет любые не-UTF-8 байты (например, старые ANSI-комментарии).
    existing = existing_raw.decode("utf-8", errors="surrogateescape")
    pattern = re.compile(
        r"\r?\n?" + re.escape(HOSTS_BEGIN) + r".*?" + re.escape(HOSTS_END) + r"\r?\n?",
        re.S,
    )
    base = pattern.sub("\n", existing).rstrip("\r\n")
    block = build_hosts_block().replace("\n", "\r\n")
    new_text = (base + "\r\n\r\n" if base else "") + block + "\r\n"
    new_bytes = new_text.encode("utf-8", errors="surrogateescape")
    if new_bytes == existing_raw:
        return False
    try:
        HOSTS_PATH.write_bytes(new_bytes)
    except OSError as exc:
        if log:
            log("WARN", f"GearUP: не удалось обновить hosts ({exc})")
        return False
    try:
        subprocess.run(
            ["ipconfig", "/flushdns"],
            capture_output=True,
            timeout=20,
            creationflags=CREATE_NO_WINDOW,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass
    if log:
        log(
            "INFO",
            f"GearUP: прописаны стабильные адреса в hosts ({len(DNS_OVERRIDES)} доменов) и сброшен кэш DNS",
        )
    return True


def remove_dns_overrides(log: Callable[[str, str], None] | None = None) -> bool:
    try:
        existing_raw = HOSTS_PATH.read_bytes()
    except OSError:
        return False
    existing = existing_raw.decode("utf-8", errors="surrogateescape")
    pattern = re.compile(
        r"\r?\n?" + re.escape(HOSTS_BEGIN) + r".*?" + re.escape(HOSTS_END) + r"\r?\n?",
        re.S,
    )
    if not pattern.search(existing):
        return False
    new_text = pattern.sub("\n", existing).rstrip("\r\n") + "\r\n"
    try:
        HOSTS_PATH.write_bytes(new_text.encode("utf-8", errors="surrogateescape"))
    except OSError as exc:
        if log:
            log("WARN", f"GearUP: не удалось очистить hosts ({exc})")
        return False
    if log:
        log("INFO", "GearUP: блок адресов удалён из hosts")
    return True


def _running_window() -> int:
    """HWND главного окна запущенного GearUP (0, если не найдено)."""
    try:
        user32 = ctypes.windll.user32
        found = [0]

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def enum_proc(hwnd, _lparam):
            text = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(hwnd, text, 256)
            if text.value == "GearUP":
                found[0] = int(hwnd)
                return False
            return True

        user32.EnumWindows(enum_proc, 0)
        return found[0]
    except Exception:  # noqa: BLE001
        return 0


def _process_running(name: str) -> bool:
    try:
        out = subprocess.run(
            ["tasklist", "/FI", f"IMAGENAME eq {name}", "/NH"],
            capture_output=True,
            timeout=10,
            creationflags=CREATE_NO_WINDOW,
            check=False,
        )
        return name.lower().encode() in out.stdout.lower().replace(b"\x00", b"")
    except (OSError, subprocess.TimeoutExpired):
        return False


def _lsp_gearup_present() -> bool:
    """Ищет записи GearUP в каталоге Winsock LSP (Protocol_Catalog9)."""
    if os.name != "nt":
        return False
    import winreg

    base = (
        r"SYSTEM\CurrentControlSet\Services\WinSock2\Parameters"
        r"\Protocol_Catalog9\Catalog_Entries"
    )

    def scan_key(key) -> bool:
        index = 0
        while True:
            try:
                _name, value, _kind = winreg.EnumValue(key, index)
            except OSError:
                break
            index += 1
            if isinstance(value, (bytes, bytearray)):
                low = bytes(value).lower()
                if b"gearup" in low or b"gunet" in low or b"host_dp" in low:
                    return True
        return False

    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base, 0, winreg.KEY_READ) as key:
            if scan_key(key):
                return True
            index = 0
            while True:
                try:
                    sub = winreg.EnumKey(key, index)
                except OSError:
                    break
                index += 1
                try:
                    with winreg.OpenKey(key, sub, 0, winreg.KEY_READ) as child:
                        if scan_key(child):
                            return True
                except OSError:
                    continue
    except OSError:
        pass
    return False


def network_drivers() -> list[dict[str, str]]:
    """Установленные сетевые драйверы/службы GearUP: WFP, TAP, WinTun, LSP.

    Возвращает список словарей ``{"name", "state", "path"}``. Учитываются только
    службы с именами/файлами GearUP (или путь внутри папки GearUP), чтобы не
    путать сторонний WinTun/TAP (например, от Netch) с драйверами GearUP.
    """
    result: list[dict[str, str]] = []
    if os.name != "nt":
        return result
    import winreg

    from .winws import service_state

    executable = find_executable()
    gear_dir = str(executable.parent).lower() if executable is not None else ""
    base = r"SYSTEM\CurrentControlSet\Services"
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base, 0, winreg.KEY_READ) as root:
            index = 0
            while True:
                try:
                    name = winreg.EnumKey(root, index)
                except OSError:
                    break
                index += 1
                low = name.lower()
                try:
                    with winreg.OpenKey(root, name, 0, winreg.KEY_READ) as key:
                        def value(field: str) -> str:
                            try:
                                return str(winreg.QueryValueEx(key, field)[0] or "")
                            except OSError:
                                return ""

                        image = value("ImagePath")
                        display = value("DisplayName")
                except OSError:
                    continue
                haystack = f"{image} {display}".lower()
                image_low = image.lower()
                is_gear = (
                    low in GEARUP_DRIVER_NAMES
                    or (gear_dir and gear_dir in haystack)
                    or any(fn in image_low for fn in _GEARUP_DRIVER_FILES if fn not in ("tap0901.sys", "wintun.sys", "wintun-amd64.sys"))
                )
                if not is_gear and (
                    "tap0901" in low or "wintun" in low
                ) and ("gearup" in haystack or "gunet" in haystack):
                    is_gear = True
                if not is_gear:
                    continue
                running = service_state(name) == 4
                result.append(
                    {
                        "name": name,
                        "state": "running" if running else "stopped",
                        "path": image or display,
                    }
                )
    except OSError:
        pass
    if _lsp_gearup_present():
        result.append(
            {
                "name": "GearUP LSP",
                "state": "installed",
                "path": "Winsock LSP catalog",
            }
        )
    result.sort(key=lambda item: item["name"].lower())
    return result


def launch() -> subprocess.Popen[bytes] | None:
    """Запускает установленный GearUP Booster (или показывает уже запущенное окно)."""
    executable = find_executable()
    if executable is None:
        raise GearUpError("GearUP Booster не установлен")
    apply_dns_overrides()
    if _process_running("gearup_booster.exe"):
        hwnd = _running_window()
        if hwnd:
            try:
                user32 = ctypes.windll.user32
                user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                user32.SetForegroundWindow(hwnd)
            except Exception:  # noqa: BLE001
                pass
        return None
    try:
        return subprocess.Popen(
            [str(executable)],
            cwd=str(executable.parent),
            close_fds=True,
        )
    except OSError as exc:
        raise GearUpError(f"Не удалось запустить GearUP Booster: {exc}") from exc


# ---------------------------------------------------------------- download URL


def _fetch_text(url: str, timeout: float = 12.0) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with _opener().open(request, timeout=timeout) as response:
        return response.read(2_000_000).decode("utf-8", errors="replace")


def _version_tuple(value: str) -> tuple[int, ...]:
    parts: list[int] = []
    for chunk in str(value).split("."):
        try:
            parts.append(int(chunk))
        except ValueError:
            parts.append(0)
    return tuple(parts) or (0,)


def fetch_download_sources(timeout: float = 12.0) -> list[str]:
    """Возвращает список официальных URL установщика (свежая версия + известная 3.11.0/9285)."""
    version = "0.0.0"
    urls: list[str] = []
    try:
        page = _fetch_text(SITE_URL, timeout)
        match = re.search(r"""["']([^"']*gearup-download[^"']*\.js)["']""", page)
        if match:
            js_url = urljoin(SITE_URL, match.group(1))
            js = _fetch_text(js_url, timeout)
            ver = re.search(r'DEFAULT_VERSION\s*:\s*"([0-9.]+)"', js)
            if ver:
                version = ver.group(1)
            for item in re.finditer(r'FALLBACK_URL\s*:\s*"([^"]+\.exe)"', js):
                found_url = item.group(1)
                vm = re.search(r"GearUP-([0-9.]+)-win\.exe", found_url)
                if vm and _version_tuple(vm.group(1)) > _version_tuple(DEFAULT_VERSION):
                    urls.append(found_url)
    except Exception:  # noqa: BLE001
        pass
    # Если сайт отдал более новую версию, чем известная, — пробуем и её (build может отличаться).
    if _version_tuple(version) > _version_tuple(DEFAULT_VERSION):
        urls.append(f"{AK_DOWNLOAD_HOST}/{DEFAULT_BUILD}/GearUP-{version}-win.exe")
        urls.append(f"{DOWNLOAD_HOST}/{DEFAULT_BUILD}/GearUP-{version}-win.exe")
    # Актуальная известная версия 3.11.0 (build 9285) — в приоритете, зеркало ak-download первым.
    urls.append(AK_FALLBACK_URL)
    urls.append(FALLBACK_URL)
    result: list[str] = []
    seen: set[str] = set()
    for url in sorted(urls, key=lambda u: 0 if "ak-download." in u else 1):
        key = url.lower()
        if key not in seen:
            seen.add(key)
            result.append(url)
    return result


# ------------------------------------------------------------------ download


def _valid_installer(path: Path) -> bool:
    try:
        if path.stat().st_size < MIN_INSTALLER_SIZE:
            return False
        with path.open("rb") as handle:
            return handle.read(2) == b"MZ"
    except OSError:
        return False


def _safe_unlink(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def _download_direct(
    url: str,
    destination: Path,
    progress: Callable[[int, int], None] | None,
    should_cancel: Callable[[], bool] | None,
    timeout: float = 8.0,
) -> None:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    with _opener().open(request, timeout=timeout) as response, destination.open("wb") as handle:
        total = int(response.headers.get("Content-Length") or 0)
        received = 0
        while True:
            if should_cancel is not None and should_cancel():
                raise GearUpError("Скачивание отменено")
            chunk = response.read(256 * 1024)
            if not chunk:
                break
            handle.write(chunk)
            received += len(chunk)
            if progress is not None:
                progress(received, total)


def _warp_ports() -> list[int]:
    ports: list[int] = []
    try:
        from . import youtube_proxy

        port = int(getattr(youtube_proxy, "_port", 0) or 0)
        if port > 0:
            ports.append(port)
    except Exception:  # noqa: BLE001
        pass
    if 40000 not in ports:
        ports.append(40000)
    return ports


def _warp_socks_port() -> int | None:
    """Порт локального SOCKS5 usque, если он сейчас слушает (быстрая проверка)."""
    for port in _warp_ports():
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1.0):
                return port
        except OSError:
            continue
    return None


def _download_via_warp(
    url: str,
    destination: Path,
    progress: Callable[[int, int], None] | None,
    should_cancel: Callable[[], bool] | None,
    timeout: float = 20.0,
) -> None:
    """Скачивание через локальный SOCKS5 usque (Cloudflare WARP)."""
    from .youtube_proxy import _recv_exact, _socks5_connect

    port = _warp_socks_port()
    if port is None:
        raise GearUpError("локальный WARP (usque) не запущен")
    current = url
    for _redirect in range(4):
        parts = urlsplit(current)
        host = parts.hostname or ""
        dest_port = parts.port or 443
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        sock = _socks5_connect(port, host, dest_port, timeout=timeout)
        tls = None
        try:
            tls = ssl.create_default_context().wrap_socket(sock, server_hostname=host)
            tls.settimeout(25.0)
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
                    raise GearUpError("соединение закрыто до получения заголовков")
                buffer += chunk
                if len(buffer) > 262144:
                    raise GearUpError("слишком большой заголовок ответа")
            head, rest = buffer.split(b"\r\n\r\n", 1)
            lines = head.split(b"\r\n")
            status_parts = lines[0].decode("latin-1", "replace").split()
            if len(status_parts) < 2 or not status_parts[1].isdigit():
                raise GearUpError("некорректный ответ сервера")
            code = int(status_parts[1])
            headers: dict[str, str] = {}
            for line in lines[1:]:
                key, _, value = line.decode("latin-1", "replace").partition(":")
                headers[key.strip().lower()] = value.strip()
            if code in (301, 302, 303, 307, 308) and headers.get("location"):
                current = urljoin(current, headers["location"])
                continue
            if code != 200:
                raise GearUpError(f"HTTP {code}")
            total = int(headers.get("content-length") or 0)
            chunked = "chunked" in headers.get("transfer-encoding", "").lower()
            if chunked:
                raise GearUpError("сервер вернул chunked-ответ (не поддерживается)")
            received = 0
            with destination.open("wb") as handle:
                if rest:
                    piece = rest[:total] if total > 0 else rest
                    handle.write(piece)
                    received += len(piece)
                    if progress is not None:
                        progress(received, total)
                while total <= 0 or received < total:
                    if should_cancel is not None and should_cancel():
                        raise GearUpError("Скачивание отменено")
                    chunk = tls.recv(256 * 1024)
                    if not chunk:
                        break
                    if total > 0:
                        chunk = chunk[: total - received]
                    handle.write(chunk)
                    received += len(chunk)
                    if progress is not None:
                        progress(received, total)
            if total > 0 and received < total:
                raise GearUpError(f"скачано только {received} из {total} байт")
            return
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
    raise GearUpError("слишком много перенаправлений")


def download_installer(
    destination: Path,
    log: Callable[[str, str], None] | None = None,
    progress: Callable[[int, int], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> Path:
    """Скачивает официальный установщик GearUP (напрямую или через локальный WARP)."""
    apply_dns_overrides(log)
    urls = fetch_download_sources()
    errors: list[str] = []
    for url in urls:
        if should_cancel is not None and should_cancel():
            raise GearUpError("Скачивание отменено")
        if log:
            log("DEBUG", f"GearUP: прямое скачивание {url}")
        try:
            _download_direct(url, destination, progress, should_cancel)
            if _valid_installer(destination):
                _log_digest(destination, log)
                return destination
            errors.append(f"{url}: установщик повреждён")
            _safe_unlink(destination)
        except GearUpError:
            raise
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{url}: {exc}")
            _safe_unlink(destination)
    if _warp_socks_port() is not None:
        if log:
            log("INFO", "GearUP: прямой доступ недоступен, скачиваю через локальный WARP (usque)…")
        for url in urls:
            if should_cancel is not None and should_cancel():
                raise GearUpError("Скачивание отменено")
            try:
                _download_via_warp(url, destination, progress, should_cancel)
                if _valid_installer(destination):
                    _log_digest(destination, log)
                    return destination
                errors.append(f"{url} (WARP): установщик повреждён")
                _safe_unlink(destination)
            except GearUpError:
                if should_cancel is not None and should_cancel():
                    raise
                errors.append(f"{url} (WARP): ошибка")
                _safe_unlink(destination)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{url} (WARP): {exc}")
                _safe_unlink(destination)
    detail = errors[-1] if errors else "нет доступных адресов"
    raise GearUpError(
        "Не удалось скачать установщик GearUP "
        f"({detail}). Проверьте интернет или включите «YouTube через WARP» "
        f"в боковой панели; также можно скачать вручную с {SITE_URL}"
    )


def _log_digest(path: Path, log: Callable[[str, str], None] | None) -> None:
    try:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return
    if log:
        size_mb = path.stat().st_size / (1024 * 1024)
        log("INFO", f"GearUP: установщик скачан ({size_mb:.1f} МБ), SHA-256: {digest}")


# ------------------------------------------------------------------- install


def _wait_installed(
    timeout: float, should_cancel: Callable[[], bool] | None
) -> Path | None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if should_cancel is not None and should_cancel():
            raise GearUpError("Установка отменена")
        executable = find_executable()
        if executable is not None:
            return executable
        time.sleep(1.0)
    return find_executable()


def install(
    log: Callable[[str, str], None] | None = None,
    progress: Callable[[int, int], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> Path:
    """Скачивает официальный установщик и устанавливает GearUP Booster."""
    executable = find_executable()
    if executable is not None:
        apply_dns_overrides(log)
        return executable
    apply_dns_overrides(log)
    temp_dir = Path(tempfile.mkdtemp(prefix="zm-gearup-"))
    try:
        setup = temp_dir / "GearUP-setup.exe"
        if log:
            log("INFO", "GearUP: скачивание официального установщика с gearupbooster.com…")
        download_installer(setup, log=log, progress=progress, should_cancel=should_cancel)
        size_mb = setup.stat().st_size / (1024 * 1024)
        target = managed_dir()
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        if log:
            log(
                "INFO",
                f"GearUP: установщик {size_mb:.0f} МБ, тихая установка в {target}…",
            )
        try:
            subprocess.run(
                [str(setup), "/silent", "/install_path", str(target)],
                timeout=420,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            if log:
                log("WARN", f"GearUP: тихая установка не удалась ({exc})")
        executable = _wait_installed(90, should_cancel)
        if executable is None:
            if log:
                log(
                    "WARN",
                    "GearUP: тихая установка не завершилась — запускаю обычный установщик…",
                )
            try:
                subprocess.run([str(setup)], timeout=900, check=False)
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise GearUpError(f"Не удалось запустить установщик GearUP: {exc}") from exc
            executable = _wait_installed(90, should_cancel)
        if executable is None:
            raise GearUpError("Установщик GearUP завершился, но GearUP Booster не найден")
        apply_dns_overrides(log)
        if log:
            log("INFO", f"GearUP Booster установлен: {executable}")
        return executable
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
