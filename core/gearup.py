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

import hashlib
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Callable
from urllib.parse import urljoin, urlsplit

SITE_URL = "https://www.gearupbooster.com/ru/"
DOWNLOAD_HOST = "https://download.booster.gearupportal.com"
AK_DOWNLOAD_HOST = "https://ak-download.booster.gearupportal.com"
DEFAULT_BUILD = "9240"
DEFAULT_VERSION = "2.59.0"
FALLBACK_URL = f"{DOWNLOAD_HOST}/{DEFAULT_BUILD}/GearUP-{DEFAULT_VERSION}-win.exe"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
UNINSTALL_KEY = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\GearUPBooster"
CREATE_NO_WINDOW = 0x08000000
MIN_INSTALLER_SIZE = 20_000_000

_EXE_NAMES = ("launcher.exe", "gearup_booster.exe")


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


def installed_version() -> str:
    info = _read_uninstall_info()
    version = info.get("DisplayVersion", "").strip()
    if version:
        return version
    executable = find_executable()
    if executable is None:
        return ""
    version_file = executable.parent / "version.txt"
    try:
        return version_file.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def launch() -> subprocess.Popen[bytes] | None:
    """Запускает установленный GearUP Booster."""
    executable = find_executable()
    if executable is None:
        raise GearUpError("GearUP Booster не установлен")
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


def fetch_download_sources(timeout: float = 12.0) -> list[str]:
    """Возвращает список официальных URL установщика (свежая версия с сайта + запасные)."""
    version = DEFAULT_VERSION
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
                urls.append(item.group(1))
            host_match = re.search(r'DOWNLOAD_URL\s*:\s*"([^"]+)"', js)
            if host_match:
                host = host_match.group(1).rstrip("/") or DOWNLOAD_HOST
                urls.append(f"{host}/{DEFAULT_BUILD}/GearUP-{version}-win.exe")
    except Exception:  # noqa: BLE001
        pass
    # Зеркало ak-download и запасные адреса (официальные хосты GearUP).
    urls.append(f"{AK_DOWNLOAD_HOST}/{DEFAULT_BUILD}/GearUP-{version}-win.exe")
    urls.append(FALLBACK_URL)
    urls.append(FALLBACK_URL.replace("https://download.", "https://ak-download."))
    result: list[str] = []
    seen: set[str] = set()
    # сначала ak-download (чаще доступен), потом download.*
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
        return executable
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
        if log:
            log("INFO", f"GearUP Booster установлен: {executable}")
        return executable
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
