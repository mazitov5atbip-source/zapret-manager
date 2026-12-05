"""Bulk Crap Uninstaller: поиск, скачивание и запуск портативной версии."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .version import APP_VERSION

OWNER = "BCUninstaller"
REPO = "Bulk-Crap-Uninstaller"
RELEASES_URL = f"https://api.github.com/repos/{OWNER}/{REPO}/releases?per_page=20"
USER_AGENT = f"ZapretManager/{APP_VERSION}"
EXE_NAMES = ("bcuninstaller.exe", "bulkcrapuninstaller.exe")


class BcuError(RuntimeError):
    pass


@dataclass(frozen=True)
class BcuRelease:
    tag: str
    asset_name: str
    url: str
    size: int = 0
    digest: str = ""
    page_url: str = ""


FALLBACK_RELEASE = BcuRelease(
    tag="v6.2",
    asset_name="BCUninstaller_6.2.0_portable.zip",
    url=(
        "https://github.com/BCUninstaller/Bulk-Crap-Uninstaller/releases/"
        "download/v6.2/BCUninstaller_6.2.0_portable.zip"
    ),
    size=79654760,
    digest="sha256:93f6c3543fdffa02159967decfb887e035b3904a7d9087f3e5d806bbf06c7b78",
    page_url="https://github.com/BCUninstaller/Bulk-Crap-Uninstaller/releases/tag/v6.2",
)


def _opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def tools_dir() -> Path:
    from . import paths

    return paths.data_dir() / "tools"


def install_dir() -> Path:
    return tools_dir() / "BCUninstaller"


def find_executable() -> Path | None:
    """Ищет BCUninstaller.exe в данных приложения и рядом с exe (Full-сборка)."""
    from . import paths

    bases = [install_dir(), paths.app_dir() / "tools" / "BCUninstaller"]
    seen: set[Path] = set()
    for base in bases:
        try:
            base = base.resolve()
        except OSError:
            continue
        if base in seen or not base.is_dir():
            continue
        seen.add(base)
        for name in EXE_NAMES:
            direct = base / name
            if direct.is_file():
                return direct
        # BCU portable может быть в подпапке вида BCUninstaller_6.2.0_portable.
        for candidate in base.rglob("*.exe"):
            if candidate.name.lower() in EXE_NAMES:
                return candidate
    return None


def is_installed() -> bool:
    return find_executable() is not None


def installed_version() -> str:
    """Версия из version.txt или имени папки, если известна."""
    exe = find_executable()
    if exe is None:
        return ""
    try:
        marker = (exe.parent / "version.txt").read_text(
            encoding="utf-8-sig", errors="replace"
        ).strip().lstrip("\ufeff")
        if marker:
            return marker
    except OSError:
        pass
    for part in exe.parts:
        lower = part.lower()
        if "bcuninstaller" in lower:
            digits = "".join(ch if ch.isdigit() or ch == "." else " " for ch in lower)
            for token in digits.split():
                if token.count(".") >= 1:
                    return token.strip(".")
    return ""


def fetch_portable(timeout: float = 15.0) -> BcuRelease:
    """Находит последний релиз с портативным zip (не 7z и не установщик)."""
    request = urllib.request.Request(
        RELEASES_URL,
        headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"},
    )
    try:
        with _opener().open(request, timeout=timeout) as response:
            releases = json.loads(response.read())
    except Exception:  # noqa: BLE001
        # GitHub API может быть недоступен или исчерпан лимит — берём
        # проверенную портативную сборку из запасного релиза.
        return FALLBACK_RELEASE
    if not isinstance(releases, list):
        return FALLBACK_RELEASE

    for release in releases:
        for asset in release.get("assets") or []:
            name = str(asset.get("name") or "")
            lower = name.lower()
            if "portable" in lower and lower.endswith((".zip", ".7z")):
                return BcuRelease(
                    tag=str(release.get("tag_name") or ""),
                    asset_name=name,
                    url=str(asset.get("browser_download_url") or ""),
                    size=int(asset.get("size") or 0),
                    digest=str(asset.get("digest") or ""),
                    page_url=str(release.get("html_url") or ""),
                )
    return FALLBACK_RELEASE


def download(
    release: BcuRelease,
    destination: Path,
    log: Callable[[str, str], None] | None = None,
    timeout: float = 180.0,
    progress: Callable[[int, int], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> Path:
    destination.parent.mkdir(parents=True, exist_ok=True)
    request = urllib.request.Request(release.url, headers={"User-Agent": USER_AGENT})
    if log:
        log("INFO", f"Скачивание BCU {release.tag}: {release.asset_name}")
    try:
        with _opener().open(request, timeout=timeout) as response, destination.open(
            "wb"
        ) as handle:
            total = int(response.headers.get("Content-Length") or release.size or 0)
            received = 0
            while True:
                if should_cancel and should_cancel():
                    raise BcuError("Скачивание отменено")
                chunk = response.read(256 * 1024)
                if not chunk:
                    break
                handle.write(chunk)
                received += len(chunk)
                if progress:
                    progress(received, total)
    except BcuError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise BcuError(f"Не удалось скачать BCU: {exc}") from exc

    if destination.suffix.lower() == ".7z":
        try:
            with destination.open("rb") as handle:
                magic = handle.read(6)
        except OSError as exc:
            raise BcuError(f"Не удалось прочитать архив BCU: {exc}") from exc
        if magic != b"7z\xbc\xaf\x27\x1c":
            raise BcuError("Скачанный файл BCU не является 7z")
    elif not zipfile.is_zipfile(destination):
        raise BcuError("Скачанный файл BCU не является zip")
    digest = hashlib.sha256()
    with destination.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    actual = digest.hexdigest()
    if log:
        log("INFO", f"BCU SHA-256: {actual}")
    if release.digest:
        expected = release.digest.lower().removeprefix("sha256:")
        if actual != expected:
            raise BcuError("SHA-256 архива BCU не совпадает с GitHub")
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
    release: BcuRelease | None = None,
    log: Callable[[str, str], None] | None = None,
    progress: Callable[[int, int], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> Path:
    """Скачивает и распаковывает BCU в %LOCALAPPDATA%\\ZapretManager\\tools."""
    release = release or fetch_portable()
    temp_dir = Path(tempfile.mkdtemp(prefix="zm-bcu-"))
    try:
        archive = download(
            release,
            temp_dir / release.asset_name,
            log,
            progress=progress,
            should_cancel=should_cancel,
        )
        unpacked = temp_dir / "unpacked"
        unpacked.mkdir(parents=True, exist_ok=True)
        try:
            if archive.suffix.lower() == ".7z":
                seven = _seven_zip()
                if seven is None:
                    raise BcuError(
                        "Для распаковки BCU нужен 7z.exe (assets\\7z)."
                    )
                completed = subprocess.run(
                    [
                        str(seven),
                        "x",
                        "-y",
                        f"-o{unpacked}",
                        str(archive),
                    ],
                    capture_output=True,
                    timeout=300,
                    creationflags=0x08000000,
                )
                if completed.returncode != 0:
                    detail = completed.stderr.decode("utf-8", errors="replace")[:500]
                    raise BcuError(f"7z не смог распаковать BCU: {detail}")
            else:
                with zipfile.ZipFile(archive) as zf:
                    zf.extractall(unpacked)
        except BcuError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise BcuError(f"Не удалось распаковать BCU: {exc}") from exc

        executable = next(
            (
                path
                for path in unpacked.rglob("*.exe")
                if path.name.lower() in EXE_NAMES
            ),
            None,
        )
        if executable is None:
            raise BcuError("В архиве BCU не найден BCUninstaller.exe")
        source = executable.parent

        target = install_dir()
        settings_data = None
        settings_path = target / "BCUninstaller.settings"
        try:
            if settings_path.is_file():
                settings_data = settings_path.read_bytes()
        except OSError:
            settings_data = None
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(source, target)
        try:
            (target / "version.txt").write_text(release.tag, encoding="utf-8")
            if settings_data is not None:
                (target / "BCUninstaller.settings").write_bytes(settings_data)
        except OSError:
            pass
        if log:
            log("INFO", f"BCU установлен: {target}")
        return target
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def remove() -> list[Path]:
    """Удаляет BCU из данных приложения и рядом с exe (Full)."""
    from . import paths

    removed: list[Path] = []
    try:
        subprocess.run(
            ["taskkill", "/F", "/IM", "BCUninstaller.exe", "/T"],
            capture_output=True,
            timeout=10,
            creationflags=0x08000000,
        )
    except (OSError, subprocess.SubprocessError):
        pass
    for target in (install_dir(), paths.app_dir() / "tools" / "BCUninstaller"):
        try:
            resolved = target.resolve()
        except OSError:
            continue
        if not resolved.is_dir():
            continue
        shutil.rmtree(resolved, ignore_errors=True)
        if not resolved.exists():
            removed.append(resolved)
    return removed


def update_available() -> tuple[bool, str]:
    """Проверяет, есть ли более новая портативная версия BCU."""
    from .updater import is_newer

    current = installed_version()
    try:
        release = fetch_portable()
    except BcuError:
        return False, ""
    if not current:
        return True, release.tag
    return is_newer(release.tag, current), release.tag


def launch() -> subprocess.Popen[bytes] | None:
    executable = find_executable()
    if executable is None:
        raise BcuError("Bulk Crap Uninstaller не установлен")
    try:
        return subprocess.Popen(
            [str(executable)],
            cwd=str(executable.parent),
            close_fds=True,
        )
    except OSError as exc:
        # Из процесса без прав администратора BCU требует UAC.
        if getattr(exc, "winerror", None) != 740:
            raise
        import ctypes

        result = ctypes.windll.shell32.ShellExecuteW(
            None, "runas", str(executable), None, str(executable.parent), 1
        )
        if int(result) <= 32:
            raise BcuError(f"Не удалось запустить BCU (код {int(result)})") from exc
        return None
