"""Discord: установка официального клиента по кнопке."""

from __future__ import annotations

import os
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Callable

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
DOWNLOAD_URL = "https://discord.com/api/download?platform=win"
CREATE_NO_WINDOW = 0x08000000


class DiscordError(RuntimeError):
    pass


def _base_dir() -> Path:
    return Path(os.environ.get("LOCALAPPDATA", "")) / "Discord"


def _version_key(path: Path) -> tuple[int, ...]:
    name = path.parent.name
    if not name.lower().startswith("app-"):
        return (0,)
    parts: list[int] = []
    for chunk in name[4:].split("."):
        try:
            parts.append(int(chunk))
        except ValueError:
            parts.append(0)
    return tuple(parts) or (0,)


def find_executable() -> Path | None:
    """Ищет Discord (Squirrel: %LOCALAPPDATA%\\Discord\\app-*\\Discord.exe)."""
    base = _base_dir()
    if not base.is_dir():
        return None
    candidates = [path for path in base.glob("app-*/Discord.exe") if path.is_file()]
    if candidates:
        return max(candidates, key=_version_key)
    launcher = base / "Discord.exe"
    if launcher.is_file():
        return launcher
    return None


def is_installed() -> bool:
    return find_executable() is not None


def installed_version() -> str:
    executable = find_executable()
    if executable is None:
        return ""
    if executable.parent.name.lower().startswith("app-"):
        return executable.parent.name[4:]
    return ""


def launch() -> subprocess.Popen[bytes] | None:
    executable = find_executable()
    if executable is None:
        raise DiscordError("Discord не установлен")
    base = _base_dir()
    update = base / "Update.exe"
    try:
        if update.is_file():
            return subprocess.Popen(
                [str(update), "--processStart", "Discord.exe"],
                cwd=str(base),
                close_fds=True,
            )
        return subprocess.Popen(
            [str(executable)],
            cwd=str(executable.parent),
            close_fds=True,
        )
    except OSError as exc:
        raise DiscordError(f"Не удалось запустить Discord: {exc}") from exc


def download_installer(
    destination: Path,
    log: Callable[[str, str], None] | None = None,
    progress: Callable[[int, int], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> Path:
    """Скачивает официальный DiscordSetup.exe (с редиректами)."""
    request = urllib.request.Request(DOWNLOAD_URL, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=30) as response, open(
            destination, "wb"
        ) as handle:
            total = int(response.headers.get("Content-Length") or 0)
            received = 0
            while True:
                if should_cancel is not None and should_cancel():
                    raise DiscordError("Скачивание отменено")
                chunk = response.read(256 * 1024)
                if not chunk:
                    break
                handle.write(chunk)
                received += len(chunk)
                if progress is not None:
                    progress(received, total)
    except DiscordError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise DiscordError(f"Не удалось скачать Discord: {exc}") from exc

    if destination.stat().st_size < 1_000_000:
        raise DiscordError("Установщик Discord скачался не полностью")
    return destination


def install(
    log: Callable[[str, str], None] | None = None,
    progress: Callable[[int, int], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> Path:
    """Скачивает и запускает официальный установщик Discord."""
    temp_dir = Path(tempfile.mkdtemp(prefix="zm-discord-"))
    setup = temp_dir / "DiscordSetup.exe"

    if log:
        log("INFO", "Discord: скачивание официального установщика…")
    download_installer(setup, log=log, progress=progress, should_cancel=should_cancel)

    size_mb = setup.stat().st_size / (1024 * 1024)
    if log:
        log("INFO", f"Discord: установщик {size_mb:.0f} МБ, запуск…")
    try:
        completed = subprocess.run(
            [str(setup), "--silent"],
            timeout=600,
            creationflags=CREATE_NO_WINDOW,
            check=False,
        )
        if completed.returncode != 0:
            if log:
                log(
                    "WARN",
                    "Discord: тихая установка вернула код "
                    f"{completed.returncode}, обычный запуск",
                )
            subprocess.run([str(setup)], timeout=600, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        if log:
            log("WARN", f"Discord: тихая установка не удалась ({exc}), обычный запуск")
        try:
            subprocess.run([str(setup)], timeout=600, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc2:
            raise DiscordError(
                f"Не удалось запустить установщик Discord: {exc2}"
            ) from exc2

    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        if should_cancel is not None and should_cancel():
            raise DiscordError("Установка отменена")
        executable = find_executable()
        if executable is not None:
            if log:
                log("INFO", f"Discord установлен: {executable}")
            return executable
        time.sleep(1)
    raise DiscordError("Установщик завершился, но Discord.exe не найден")
