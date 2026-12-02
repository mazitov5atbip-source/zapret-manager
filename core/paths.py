"""Пути приложения, права администратора и авто-поиск папки zapret."""

from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import sys
from ctypes import wintypes
from functools import lru_cache
from pathlib import Path

APP_NAME = "ZapretManager"
APP_TITLE = "Zapret Manager"
MUTEX_NAME = "ZapretManager_SingleInstance_v1"
PORTABLE_FLAGS = ("portable.flag", ".portable", "portable.txt")


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def app_dir() -> Path:
    """Папка, где лежит exe (или корень проекта при запуске из исходников)."""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def _is_dir_writable(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / f".write-test-{os.getpid()}"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


@lru_cache(maxsize=1)
def data_dir() -> Path:
    """Папка для config.json, логов и обновлений.

    Обычно это %LOCALAPPDATA%\\ZapretManager — она не зависит от того, куда
    переместили exe. Если рядом с exe лежит portable.flag (или .portable /
    portable.txt), настройки хранятся рядом с exe, как в портативной сборке.
    """
    base = app_dir()
    if not is_frozen():
        return base
    if any((base / flag).is_file() for flag in PORTABLE_FLAGS) and _is_dir_writable(base):
        return base
    fallback = Path(os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or Path.home()) / APP_NAME
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback


def config_path() -> Path:
    path = data_dir() / "config.json"
    legacy = app_dir() / "config.json"
    if not path.is_file() and legacy != path and legacy.is_file():
        try:
            shutil.copy2(legacy, path)
        except OSError:
            pass
    return path


def logs_dir() -> Path:
    path = data_dir() / "logs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def message_box(text: str, title: str = APP_TITLE, icon: int = 0x10) -> None:
    """MessageBox без Qt — можно вызывать до создания QApplication."""
    try:
        ctypes.windll.user32.MessageBoxW(None, text, title, icon)
    except Exception:
        print(f"{title}: {text}")


def relaunch_as_admin(extra_args: list[str] | None = None) -> bool:
    """Перезапускает приложение с правами администратора. True — запуск инициирован."""
    args = list(extra_args if extra_args is not None else sys.argv[1:])
    if is_frozen():
        exe = sys.executable
        params = subprocess.list2cmdline(args)
    else:
        exe = sys.executable
        script = str(Path(__file__).resolve().parent.parent / "app.py")
        params = subprocess.list2cmdline([script, *args])

    try:
        result = ctypes.windll.shell32.ShellExecuteW(
            None, "runas", exe, params, str(app_dir()), 1
        )
        return int(result) > 32
    except Exception:
        return False


class SingleInstance:
    """Именованный мьютекс, чтобы не запускать два экземпляра."""

    ERROR_ALREADY_EXISTS = 183

    def __init__(self, name: str = MUTEX_NAME) -> None:
        self._handle = None
        self._name = name

    def acquire(self) -> bool:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        self._handle = kernel32.CreateMutexW(None, False, self._name)
        if not self._handle:
            return True  # не смогли создать — не блокируем запуск
        return ctypes.get_last_error() != self.ERROR_ALREADY_EXISTS

    def release(self) -> None:
        if self._handle:
            try:
                ctypes.windll.kernel32.CloseHandle(self._handle)
            finally:
                self._handle = None


def is_zapret_root(path: Path) -> bool:
    try:
        executable = (path / "bin" / "winws.exe").is_file() or (
            path / "bin" / "winws2.exe"
        ).is_file()
        return executable and any(path.glob("general*.bat"))
    except OSError:
        return False


def _exe_mtime(path: Path) -> float:
    """Время изменения winws.exe/winws2.exe; 0, если файлов нет."""
    for name in ("winws.exe", "winws2.exe"):
        try:
            return (path / "bin" / name).stat().st_mtime
        except OSError:
            continue
    return 0.0


def resolve_root(path: Path) -> Path | None:
    """Если выбрана родительская папка — ищем внутри подпапку с zapret."""
    if is_zapret_root(path):
        return path
    try:
        candidates = [p for p in path.iterdir() if p.is_dir() and is_zapret_root(p)]
    except OSError:
        return None
    if not candidates:
        return None
    candidates.sort(key=_exe_mtime, reverse=True)
    return candidates[0]


def _search_bases() -> list[Path]:
    bases: list[Path] = [app_dir(), app_dir().parent, Path.cwd()]
    home = Path.home()
    bases += [home / "Desktop", home / "Downloads", home / "Documents"]
    one_drive = Path(os.environ.get("OneDrive", "")) if os.environ.get("OneDrive") else None
    if one_drive:
        bases.append(one_drive / "Desktop")
    bases += list(Path.cwd().parents)[:3]
    return bases


def find_zapret_root(
    explicit: str | None = None,
    configured: str | None = None,
) -> tuple[Path | None, list[Path]]:
    """Ищет папку zapret. Возвращает (найденная, все найденные кандидаты)."""
    checked: set[Path] = set()
    found: dict[str, Path] = {}

    def try_path(raw: str | Path | None) -> Path | None:
        if not raw:
            return None
        try:
            path = Path(raw).expanduser().resolve()
        except (OSError, ValueError):
            return None
        if path in checked:
            return None
        checked.add(path)
        resolved = resolve_root(path)
        if resolved:
            found.setdefault(str(resolved).lower(), resolved)
        return resolved

    for raw in (explicit, configured):
        resolved = try_path(raw)
        if resolved:
            return resolved, list(found.values())

    for base in _search_bases():
        if try_path(base):
            continue
        # заглядываем на 2 уровня вглубь (Desktop/Downloads/OneDrive)
        try:
            if not base.is_dir():
                continue
            for child in base.iterdir():
                if child.is_dir() and try_path(child):
                    break
        except OSError:
            continue

    if not found:
        return None, []

    def rank(path: Path) -> tuple[int, float]:
        name_score = 2 if "zapret" in path.name.lower() else 0
        return name_score, _exe_mtime(path)

    ordered = sorted(found.values(), key=rank, reverse=True)
    return ordered[0], ordered
