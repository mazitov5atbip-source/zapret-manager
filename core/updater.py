"""Обновление zapret-discord-youtube с GitHub.

Проверяет последний релиз Flowseal/zapret-discord-youtube, скачивает архив
тега (codeload.github.com), проверяет структуру и аккуратно устанавливает
файлы в папку zapret, сохраняя пользовательские списки.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import flowseal_fetch
from .version import APP_VERSION

OWNER = "Flowseal"
REPO = "zapret-discord-youtube"
API_URL = f"https://api.github.com/repos/{OWNER}/{REPO}/releases/latest"
RELEASES_URL = f"https://github.com/{OWNER}/{REPO}/releases/latest"
CODELOAD_URL = f"https://codeload.github.com/{OWNER}/{REPO}/zip/refs/tags/{{tag}}"
USER_AGENT = f"ZapretManager/{APP_VERSION}"

USER_FILES = (
    "list-general-user.txt",
    "list-exclude-user.txt",
    "ipset-exclude-user.txt",
)

_VERSION_RE = re.compile(r"(\d+(?:\.\d+)*)")


class UpdaterError(RuntimeError):
    """Ошибка проверки или установки обновления."""


@dataclass(frozen=True)
class ReleaseInfo:
    tag: str
    page_url: str
    zip_url: str
    size: int = 0
    published_at: str = ""
    digest: str = ""

    @property
    def version(self) -> tuple[int, ...]:
        return parse_version(self.tag)


def parse_version(value: str) -> tuple[int, ...]:
    match = _VERSION_RE.search(value or "")
    if not match:
        return ()
    return tuple(int(part) for part in match.group(1).split("."))


def is_newer(remote: str, local: str | None) -> bool:
    """True, если на GitHub версия новее установленной (или локальная неизвестна)."""
    remote_parts = parse_version(remote)
    if not remote_parts:
        return False
    if not local:
        return True
    local_parts = parse_version(local)
    if not local_parts:
        return True
    width = max(len(remote_parts), len(local_parts))
    remote_padded = remote_parts + (0,) * (width - len(remote_parts))
    local_padded = local_parts + (0,) * (width - len(local_parts))
    return remote_padded > local_padded


def detect_local_version(root: Path | None) -> str:
    """Пытается понять установленную версию по имени папки zapret-...-1.10.4."""
    if root is None:
        return ""
    match = re.search(r"(\d+\.\d+(?:\.\d+)*)$", root.name)
    return match.group(1) if match else ""


def _open(request: urllib.request.Request, timeout: float):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return opener.open(request, timeout=timeout)


def _tag_from_redirect(timeout: float) -> str:
    request = urllib.request.Request(RELEASES_URL, headers={"User-Agent": USER_AGENT})
    try:
        with _open(request, timeout) as response:
            url = response.geturl()
        match = re.search(r"/releases/tag/([^/?#]+)", url)
        if match:
            return urllib.parse.unquote(match.group(1))
    except Exception as exc:  # noqa: BLE001
        raise UpdaterError(f"GitHub недоступен: {exc}") from exc
    raise UpdaterError("Не удалось определить последнюю версию на GitHub")


def _release_from_api(data: dict) -> ReleaseInfo:
    tag = str(data.get("tag_name") or "").strip()
    if not tag:
        raise UpdaterError("В ответе GitHub нет tag_name")

    # Приоритет — codeload (архив тега). Запасной — zip из релиза, если он есть.
    zip_url = CODELOAD_URL.format(tag=tag)
    size = 0
    digest = ""
    for asset in data.get("assets") or []:
        name = str(asset.get("name") or "").lower()
        if name.endswith(".zip") and "zapret" in name:
            zip_url = str(asset.get("browser_download_url") or zip_url)
            size = int(asset.get("size") or 0)
            digest = str(asset.get("digest") or "")
            break

    return ReleaseInfo(
        tag=tag,
        page_url=str(data.get("html_url") or f"https://github.com/{OWNER}/{REPO}/releases/tag/{tag}"),
        zip_url=zip_url,
        size=size,
        published_at=str(data.get("published_at") or ""),
        digest=digest,
    )


def fetch_latest(timeout: float = 12.0) -> ReleaseInfo:
    """Возвращает последний релиз. Бросает UpdaterError при сетевой ошибке."""
    request = urllib.request.Request(
        API_URL,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/vnd.github+json",
        },
    )
    try:
        with _open(request, timeout) as response:
            data = json.loads(response.read())
    except urllib.error.HTTPError as exc:
        if exc.code in (403, 429):
            # Лимит GitHub API: сначала пробуем API через WARP (другой IP),
            # затем — узнать тег по редиректу.
            try:
                raw = flowseal_fetch.fetch_via_warp_bytes(
                    API_URL, timeout=timeout, max_bytes=2 * 1024 * 1024
                )
                return _release_from_api(json.loads(raw.decode("utf-8")))
            except Exception:  # noqa: BLE001
                tag = _tag_from_redirect(timeout)
                return ReleaseInfo(
                    tag=tag,
                    page_url=f"https://github.com/{OWNER}/{REPO}/releases/tag/{tag}",
                    zip_url=CODELOAD_URL.format(tag=tag),
                )
        raise UpdaterError(f"GitHub API: HTTP {exc.code}") from exc
    except Exception as direct_exc:  # noqa: BLE001
        # Прямой GitHub API недоступен — пробуем через локальный WARP.
        try:
            raw, _how = flowseal_fetch.fetch_bytes(
                API_URL,
                timeout=timeout,
                max_bytes=2 * 1024 * 1024,
                accept="application/vnd.github+json",
                label="GitHub API",
            )
            data = json.loads(raw.decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            raise UpdaterError(
                f"Не удалось проверить обновления: {direct_exc}; {exc}"
            ) from exc
    return _release_from_api(data)


def _validate_archive(
    destination: Path,
    release: ReleaseInfo,
    url: str,
    log: Callable[[str, str], None] | None = None,
) -> None:
    if destination.stat().st_size < 100_000:
        raise UpdaterError("скачанный архив слишком мал")
    if not zipfile.is_zipfile(destination):
        raise UpdaterError("скачанный файл не является zip")
    digest = hashlib.sha256()
    with destination.open("rb") as handle:
        for chunk in iter(lambda: handle.read(128 * 1024), b""):
            digest.update(chunk)
    actual = digest.hexdigest()
    if log:
        log("INFO", f"SHA-256 архива: {actual}")
    if release.digest and url == release.zip_url:
        expected = release.digest.lower()
        if expected.startswith("sha256:"):
            expected = expected[7:]
        if actual.lower() != expected:
            raise UpdaterError("SHA-256 архива не совпадает с GitHub")
        if log:
            log("INFO", "SHA-256 совпадает с релизом GitHub")


def download(
    release: ReleaseInfo,
    destination: Path,
    log: Callable[[str, str], None] | None = None,
    timeout: float = 60.0,
) -> Path:
    """Скачивает zip релиза (напрямую, запасной URL и через WARP)."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    urls = [release.zip_url]
    fallback = f"https://github.com/{OWNER}/{REPO}/archive/refs/tags/{release.tag}.zip"
    if fallback not in urls:
        urls.append(fallback)

    last_error: Exception | None = None
    for url in urls:
        for attempt in (1, 2):
            if log:
                log("INFO", f"Скачивание zapret {release.tag}: {url}")
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            try:
                with _open(request, timeout) as response, destination.open("wb") as handle:
                    shutil.copyfileobj(response, handle, length=64 * 1024)
                _validate_archive(destination, release, url, log)
                return destination
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                if log:
                    log("WARN", f"Не удалось скачать ({attempt}/2): {exc}")
                time.sleep(1.0)
        # Прямой GitHub недоступен — пробуем через локальный WARP (usque).
        try:
            if log:
                log("INFO", f"Скачивание zapret {release.tag} через локальный WARP: {url}")
            flowseal_fetch.download_via_warp(url, destination, timeout=30.0)
            _validate_archive(destination, release, url, log)
            return destination
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            if log:
                log("WARN", f"Не удалось скачать через WARP: {exc}")
    raise UpdaterError(f"Не удалось скачать обновление: {last_error}")


def _safe_extract(zf: zipfile.ZipFile, destination: Path) -> None:
    """Безопасная распаковка: без path traversal, абсолютных путей и бомб."""
    root = destination.resolve()
    total = 0
    count = 0
    for info in zf.infolist():
        name = info.filename.replace("\\", "/")
        parts = [part for part in name.split("/") if part not in ("", ".")]
        if (
            name.startswith("/")
            or ":" in name
            or any(part == ".." for part in parts)
            or not parts
        ):
            raise UpdaterError(f"небезопасный путь в архиве: {info.filename!r}")
        target = (root.joinpath(*parts)).resolve()
        if not target.is_relative_to(root):
            raise UpdaterError(f"путь за пределами папки: {info.filename!r}")
        count += 1
        total += int(info.file_size or 0)
        if count > 5000 or total > 500 * 1024 * 1024:
            raise UpdaterError("архив слишком большой (защита от zip-бомбы)")
        if info.is_dir():
            target.mkdir(parents=True, exist_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        with zf.open(info) as src, target.open("wb") as dst:
            shutil.copyfileobj(src, dst, length=128 * 1024)


def extract(archive: Path, destination: Path) -> Path:
    """Распаковывает архив и находит корень с bin/winws.exe."""
    destination.mkdir(parents=True, exist_ok=True)
    try:
        with zipfile.ZipFile(archive) as zf:
            _safe_extract(zf, destination)
    except UpdaterError:
        raise
    except (OSError, zipfile.BadZipFile) as exc:
        raise UpdaterError(f"Не удалось распаковать архив: {exc}") from exc

    for candidate in list(destination.rglob("winws.exe")) + list(
        destination.rglob("winws2.exe")
    ):
        root = candidate.parent.parent
        if (root / "bin" / candidate.name).is_file() and list(root.glob("general*.bat")):
            return root
    raise UpdaterError("В архиве нет bin/winws.exe и general*.bat")


def _read_lines(path: Path) -> list[str]:
    try:
        return path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    except OSError:
        return []


def _merge_user_file(path: Path, previous: list[str]) -> None:
    """Оставляет новые значения и добавляет строки пользователя без дублей."""
    current = _read_lines(path)
    known = {line.strip().lower() for line in current if line.strip()}
    extra = [
        line
        for line in previous
        if line.strip() and line.strip().lower() not in known
    ]
    if not extra:
        return
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        if current and current[-1].strip():
            handle.write("\n")
        handle.write("\n".join(extra) + "\n")


def _files_equal(left: Path, right: Path) -> bool:
    """Одинаковые ли файлы (по содержимому)."""
    try:
        if left.stat().st_size != right.stat().st_size:
            return False
        with left.open("rb") as first, right.open("rb") as second:
            while True:
                chunk = first.read(128 * 1024)
                if chunk != second.read(128 * 1024):
                    return False
                if not chunk:
                    return True
    except OSError:
        return False


def _stop_windivert(
    log: Callable[[str, str], None] | None = None,
) -> None:
    if log:
        log("WARN", "Файл занят: пробую остановить службу WinDivert")
    try:
        subprocess.run(
            ["sc", "stop", "WinDivert"],
            capture_output=True,
            timeout=10,
            creationflags=0x08000000,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def _copy_file(
    source: Path,
    target: Path,
    log: Callable[[str, str], None] | None = None,
    attempts: int = 30,
) -> None:
    """Копирует файл, пережидая блокировку (WinDivert64.sys держит драйвер)."""
    last_error: OSError | None = None
    for attempt in range(attempts):
        try:
            shutil.copy2(source, target)
            return
        except PermissionError as exc:
            last_error = exc
            if log and attempt == 0:
                log("WARN", f"Файл занят, ждём освобождения: {target.name}")
            if attempt == 10:
                _stop_windivert(log)
        except OSError as exc:
            raise UpdaterError(f"Не удалось скопировать {target.name}: {exc}") from exc
        time.sleep(0.5)
    raise UpdaterError(
        f"Файл занят другим процессом: {target}"
    ) from last_error


def install_release(
    root: Path,
    source: Path,
    backup_root: Path,
    log: Callable[[str, str], None] | None = None,
) -> tuple[Path, list[str]]:
    """Устанавливает новую версию поверх root, сохраняя пользовательские списки."""
    messages: list[str] = []
    executable = (source / "bin" / "winws.exe").is_file() or (
        source / "bin" / "winws2.exe"
    ).is_file()
    if not executable:
        raise UpdaterError("В новой версии нет bin/winws.exe")
    if not list(source.glob("general*.bat")):
        raise UpdaterError("В новой версии нет general*.bat")

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = backup_root / f"zapret-{root.name}-{stamp}"
    backup_root.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copytree(root, backup)
        messages.append(f"Резервная копия: {backup}")
    except OSError as exc:
        raise UpdaterError(f"Не удалось создать резервную копию: {exc}") from exc

    preserved_lists = {
        name: _read_lines(root / "lists" / name) for name in USER_FILES
    }
    game_filter = root / "utils" / "game_filter.enabled"
    game_filter_data = game_filter.read_bytes() if game_filter.is_file() else None

    copied = 0
    try:
        for item in source.rglob("*"):
            relative = item.relative_to(source)
            target = root / relative
            if item.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.is_file() and _files_equal(item, target):
                continue
            _copy_file(item, target, log)
            copied += 1
        source_bats = {item.name.lower() for item in source.glob("general*.bat")}
        for stale in root.glob("general*.bat"):
            if stale.name.lower() not in source_bats:
                try:
                    stale.unlink()
                except OSError:
                    pass
    except UpdaterError as exc:
        if log:
            log("ERROR", f"Установка не удалась, файлы в резервной копии: {exc}")
        try:
            shutil.copytree(backup, root, dirs_exist_ok=True)
            messages.append("Выполнен откат из резервной копии")
        except OSError:
            pass
        raise
    except OSError as exc:
        if log:
            log("ERROR", f"Установка не удалась, файлы в резервной копии: {exc}")
        try:
            shutil.copytree(backup, root, dirs_exist_ok=True)
            messages.append("Выполнен откат из резервной копии")
        except OSError:
            pass
        raise UpdaterError(f"Не удалось установить файлы: {exc}") from exc

    for name, previous in preserved_lists.items():
        if previous:
            try:
                _merge_user_file(root / "lists" / name, previous)
            except OSError:
                pass
    if game_filter_data is not None:
        try:
            (root / "utils").mkdir(parents=True, exist_ok=True)
            game_filter.write_bytes(game_filter_data)
        except OSError:
            pass

    messages.append(f"Обновлено файлов: {copied}")
    _prune_backups(backup_root)
    return backup, messages


def _prune_backups(backup_root: Path, keep: int = 3) -> None:
    try:
        backups = sorted(
            (path for path in backup_root.iterdir() if path.is_dir()),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        return
    for stale in backups[keep:]:
        shutil.rmtree(stale, ignore_errors=True)

def list_backups(backup_root: Path) -> list[Path]:
    """Список резервных копий zapret, свежие сверху."""
    try:
        return sorted(
            (path for path in backup_root.iterdir() if path.is_dir()),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        return []


def restore_backup(root: Path, backup: Path) -> list[str]:
    """Возвращает файлы zapret из резервной копии."""
    if not (backup / "bin" / "winws.exe").is_file() and not (
        backup / "bin" / "winws2.exe"
    ).is_file():
        raise UpdaterError(f"В резервной копии нет bin\\winws.exe: {backup}")
    if not list(backup.glob("general*.bat")):
        raise UpdaterError(f"В резервной копии нет general*.bat: {backup}")
    try:
        shutil.copytree(backup, root, dirs_exist_ok=True)
    except OSError as exc:
        raise UpdaterError(f"Не удалось восстановить резервную копию: {exc}") from exc
    return [f"Восстановлено из резервной копии: {backup}"]
