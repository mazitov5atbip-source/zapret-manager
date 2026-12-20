"""Netch — открытый игровой прокси-клиент (GPL-3.0), портативная установка с GitHub.

Netch (https://github.com/netchx/netch) — открытая альтернатива игровым
ускорителям: маршрутизирует трафик выбранных игр через ваши прокси-серверы
(Mihomo / sing-box / Xray), содержит сотни готовых игровых правил. Собственных
серверов-релеев, как у GearUP, не предоставляет — нужен свой прокси/VPN или
подписка. Портативная сборка self-contained (WinUI x64) распаковывается
в %LOCALAPPDATA%\\ZapretManager\\tools\\Netch.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .version import APP_VERSION

OWNER = "netchx"
REPO = "netch"
REPO_URL = f"https://github.com/{OWNER}/{REPO}"
GUIDE_URL = "https://netchx.github.io/guide/"
RELEASES_URL = f"https://api.github.com/repos/{OWNER}/{REPO}/releases/latest"
USER_AGENT = f"ZapretManager/{APP_VERSION}"
CREATE_NO_WINDOW = 0x08000000
EXE_NAMES = ("netch.app.exe", "netch.exe")


class NetchError(RuntimeError):
    pass


@dataclass(frozen=True)
class NetchRelease:
    tag: str
    asset_name: str
    url: str
    size: int = 0
    digest: str = ""
    page_url: str = ""


FALLBACK_RELEASE = NetchRelease(
    tag="2.2.0",
    asset_name="Netch-2.2.0-winui-x64-self-contained.7z",
    url=(
        f"https://github.com/{OWNER}/{REPO}/releases/download/2.2.0/"
        "Netch-2.2.0-winui-x64-self-contained.7z"
    ),
    size=53319959,
    page_url=f"{REPO_URL}/releases/tag/2.2.0",
)


def _opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def tools_dir() -> Path:
    from . import paths

    return paths.data_dir() / "tools"


def install_dir() -> Path:
    return tools_dir() / "Netch"


def _find_exe_in(base: Path) -> Path | None:
    if not base.is_dir():
        return None
    for name in EXE_NAMES:
        candidate = base / name
        if candidate.is_file():
            return candidate
    try:
        for candidate in base.iterdir():
            if candidate.is_dir():
                for name in EXE_NAMES:
                    nested = candidate / name
                    if nested.is_file():
                        return nested
    except OSError:
        pass
    return None


def find_executable() -> Path | None:
    """Ищет Netch.App.exe в данных приложения и рядом с exe (Full-сборка)."""
    from . import paths

    bases = [install_dir(), paths.app_dir() / "tools" / "Netch"]
    seen: set[Path] = set()
    for base in bases:
        try:
            resolved = base.resolve()
        except OSError:
            resolved = base
        if resolved in seen:
            continue
        seen.add(resolved)
        exe = _find_exe_in(resolved)
        if exe is not None:
            return exe
    return None


def is_installed() -> bool:
    return find_executable() is not None


def installed_version() -> str:
    marker = install_dir() / "version.txt"
    try:
        version = marker.read_text(encoding="utf-8").strip()
    except OSError:
        version = ""
    if version:
        return version
    executable = find_executable()
    if executable is not None:
        parent_marker = executable.parent / "version.txt"
        try:
            return parent_marker.read_text(encoding="utf-8").strip()
        except OSError:
            pass
    return ""


def _asset_score(name: str) -> int:
    low = name.lower()
    if not low.endswith((".7z", ".zip")):
        return -100
    score = 0
    if "self-contained" in low:
        score += 4
    if "framework-dependent" in low:
        score -= 2
    if "winui-x64" in low or "win-x64" in low or "x64" in low:
        score += 2
    if low.endswith(".7z"):
        score += 1
    return score


def fetch_release(timeout: float = 15.0) -> NetchRelease:
    """Последний релиз Netch с GitHub (при ошибке — проверенная запасная версия)."""
    request = urllib.request.Request(
        RELEASES_URL,
        headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"},
    )
    try:
        with _opener().open(request, timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8"))
    except Exception:  # noqa: BLE001
        return FALLBACK_RELEASE
    tag = str(data.get("tag_name") or "").strip().lstrip("vV") or FALLBACK_RELEASE.tag
    assets = [item for item in (data.get("assets") or []) if isinstance(item, dict)]
    best: tuple[int, dict] | None = None
    for asset in assets:
        name = str(asset.get("name") or "")
        score = _asset_score(name)
        if score < 0 or not asset.get("browser_download_url"):
            continue
        if best is None or score > best[0]:
            best = (score, asset)
    if best is None:
        return FALLBACK_RELEASE
    asset = best[1]
    name = str(asset.get("name") or FALLBACK_RELEASE.asset_name)
    url = str(asset.get("browser_download_url") or FALLBACK_RELEASE.url)
    digest = str(asset.get("digest") or "")
    return NetchRelease(
        tag=tag,
        asset_name=name,
        url=url,
        size=int(asset.get("size") or 0),
        digest=digest,
        page_url=str(data.get("html_url") or f"{REPO_URL}/releases/tag/{tag}"),
    )


def download(
    release: NetchRelease,
    destination: Path,
    log: Callable[[str, str], None] | None = None,
    progress: Callable[[int, int], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> Path:
    request = urllib.request.Request(
        release.url, headers={"User-Agent": USER_AGENT, "Accept": "application/octet-stream"}
    )
    try:
        with _opener().open(request, timeout=30) as response, destination.open("wb") as handle:
            total = int(response.headers.get("Content-Length") or release.size or 0)
            received = 0
            while True:
                if should_cancel is not None and should_cancel():
                    raise NetchError("Скачивание отменено")
                chunk = response.read(256 * 1024)
                if not chunk:
                    break
                handle.write(chunk)
                received += len(chunk)
                if progress is not None:
                    progress(received, total)
    except NetchError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise NetchError(f"Не удалось скачать Netch: {exc}") from exc

    try:
        with destination.open("rb") as handle:
            magic = handle.read(6)
    except OSError as exc:
        raise NetchError(f"Не удалось прочитать архив Netch: {exc}") from exc
    if destination.suffix.lower() == ".7z":
        if magic != b"7z\xbc\xaf\x27\x1c":
            raise NetchError("Скачанный файл Netch не является 7z")
    elif not magic.startswith(b"PK"):
        raise NetchError("Скачанный файл Netch не является архивом")

    digest = hashlib.sha256()
    with destination.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    actual = digest.hexdigest()
    if log:
        log("INFO", f"Netch SHA-256: {actual}")
    if release.digest:
        expected = release.digest.lower().removeprefix("sha256:")
        if actual != expected:
            raise NetchError("SHA-256 архива Netch не совпадает с GitHub")
    return destination


def _seven_zip() -> Path | None:
    from . import paths

    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", "")
    if meipass:
        candidates.append(Path(meipass) / "assets" / "7z" / "7z.exe")
    candidates.append(paths.app_dir() / "assets" / "7z" / "7z.exe")
    candidates.extend(
        [
            Path(r"C:\Program Files\7-Zip\7z.exe"),
            Path(r"C:\Program Files (x86)\7-Zip\7z.exe"),
        ]
    )
    return next((path for path in candidates if path.is_file()), None)


def install(
    log: Callable[[str, str], None] | None = None,
    progress: Callable[[int, int], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> Path:
    """Скачивает и распаковывает портативный Netch в tools\\Netch."""
    if log:
        log("INFO", "Netch: получение информации о последнем релизе на GitHub…")
    release = fetch_release()
    temp_dir = Path(tempfile.mkdtemp(prefix="zm-netch-"))
    try:
        size_mb = release.size / (1024 * 1024) if release.size else 0
        if log:
            log(
                "INFO",
                f"Netch: {release.tag}, {release.asset_name}"
                + (f" ({size_mb:.0f} МБ)" if size_mb else ""),
            )
        archive = download(
            release,
            temp_dir / release.asset_name,
            log,
            progress=progress,
            should_cancel=should_cancel,
        )
        unpacked = temp_dir / "unpacked"
        unpacked.mkdir(parents=True, exist_ok=True)
        if archive.suffix.lower() == ".7z":
            seven = _seven_zip()
            if seven is None:
                raise NetchError("Для распаковки Netch нужен 7z.exe (assets\\7z).")
            try:
                completed = subprocess.run(
                    [str(seven), "x", "-y", f"-o{unpacked}", str(archive)],
                    capture_output=True,
                    timeout=300,
                    creationflags=CREATE_NO_WINDOW,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise NetchError(f"Не удалось запустить 7z для Netch: {exc}") from exc
            if completed.returncode != 0:
                detail = completed.stderr.decode("utf-8", errors="replace")[:500]
                raise NetchError(f"7z не смог распаковать Netch: {detail}")
        else:
            import zipfile

            try:
                with zipfile.ZipFile(archive) as zf:
                    zf.extractall(unpacked)
            except Exception as exc:  # noqa: BLE001
                raise NetchError(f"Не удалось распаковать Netch: {exc}") from exc

        executable = None
        for name in EXE_NAMES:
            direct = unpacked / name
            if direct.is_file():
                executable = direct
                break
        if executable is None:
            for path in unpacked.rglob("*.exe"):
                if path.name.lower() in EXE_NAMES:
                    executable = path
                    break
        if executable is None:
            raise NetchError("В архиве Netch не найден Netch.App.exe")
        source = executable.parent
        target = install_dir()
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
            if target.exists():
                raise NetchError(
                    "Не удалось заменить папку Netch — возможно, Netch запущен. Закройте его и повторите."
                )
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(source, target)
        try:
            (target / "version.txt").write_text(release.tag, encoding="utf-8")
        except OSError:
            pass
        installed = find_executable()
        if installed is None:
            raise NetchError("Netch распакован, но Netch.App.exe не найден")
        if log:
            log("INFO", f"Netch {release.tag} установлен: {installed}")
        return installed
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def launch() -> subprocess.Popen[bytes] | None:
    executable = find_executable()
    if executable is None:
        raise NetchError("Netch не установлен")
    try:
        return subprocess.Popen(
            [str(executable)],
            cwd=str(executable.parent),
            close_fds=True,
        )
    except OSError as exc:
        raise NetchError(f"Не удалось запустить Netch: {exc}") from exc


def remove() -> list[Path]:
    removed: list[Path] = []
    target = install_dir()
    if target.exists():
        shutil.rmtree(target, ignore_errors=True)
        if not target.exists():
            removed.append(target)
    return removed
