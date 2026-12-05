"""Файловый лог приложения: суточная и размерная ротация, очистка."""

from __future__ import annotations

import os
import threading
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

LEVELS = {"DEBUG": 10, "INFO": 20, "WARN": 30, "ERROR": 40}
DEFAULT_LEVEL = "INFO"


class FileLogger:
    def __init__(
        self,
        directory: Path,
        keep_days: int = 14,
        level: str = DEFAULT_LEVEL,
        max_bytes: int = 10 * 1024 * 1024,
    ) -> None:
        self.directory = directory
        self.keep_days = keep_days
        self.level = level.upper() if level.upper() in LEVELS else DEFAULT_LEVEL
        self.max_bytes = max(1024 * 1024, int(max_bytes))
        self._lock = threading.Lock()
        self._date = ""
        self._path: Path | None = None
        self._handle = None

    def configure(
        self,
        level: str | None = None,
        max_bytes: int | None = None,
        keep_days: int | None = None,
    ) -> None:
        with self._lock:
            if level:
                normalized = level.upper()
                if normalized in LEVELS:
                    self.level = normalized
            if max_bytes:
                self.max_bytes = max(1024 * 1024, int(max_bytes))
            if keep_days:
                self.keep_days = max(1, int(keep_days))

    def _base_path(self, today: str) -> Path:
        return self.directory / f"app-{today}.log"

    def _rotate(self) -> None:
        if self._handle is not None:
            try:
                self._handle.close()
            except OSError:
                pass
            self._handle = None
        if self._path is None or not self._path.is_file():
            return
        index = 1
        while True:
            rotated = self._path.with_name(
                f"{self._path.stem}.{index}{self._path.suffix}"
            )
            if not rotated.exists():
                try:
                    os.replace(self._path, rotated)
                except OSError:
                    return
                return
            index += 1

    def _handle_for_today(self):
        today = datetime.now().strftime("%Y-%m-%d")
        if self._handle is not None and self._date == today:
            try:
                if self._path is not None and self._path.stat().st_size >= self.max_bytes:
                    self._rotate()
                else:
                    return self._handle
            except OSError:
                self._rotate()
        if self._handle is not None:
            try:
                self._handle.close()
            except OSError:
                pass
        self._date = today
        self._path = self._base_path(today)
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            self._handle = open(self._path, "a", encoding="utf-8", newline="\n")  # noqa: SIM115
        except OSError:
            self._handle = None
        return self._handle

    def write(self, level: str, message: str) -> str:
        level = level.upper() if level.upper() in LEVELS else "INFO"
        stamp = datetime.now().strftime("%H:%M:%S")
        line = f"[{stamp}] {level:<5} {message}"
        if LEVELS.get(level, 20) < LEVELS.get(self.level, 20):
            return line
        with self._lock:
            try:
                handle = self._handle_for_today()
                if handle is not None:
                    handle.write(line + "\n")
                    handle.flush()
            except OSError:
                pass
        return line

    def close(self) -> None:
        with self._lock:
            if self._handle is not None:
                try:
                    self._handle.close()
                finally:
                    self._handle = None


def _archive_file(archive_dir: Path, path: Path) -> None:
    try:
        archive_dir.mkdir(parents=True, exist_ok=True)
        month = datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m")
        archive = archive_dir / f"logs-{month}.zip"
        with zipfile.ZipFile(archive, "a", zipfile.ZIP_DEFLATED) as zf:
            existing = set(zf.namelist())
            if path.name not in existing:
                zf.write(path, arcname=path.name)
        path.unlink()
    except OSError:
        pass


def prune_logs(
    directory: Path,
    keep_days: int = 14,
    total_mb: int = 200,
    winws_keep: int = 100,
    winws_keep_days: int = 14,
    crash_keep: int = 20,
    crash_days: int = 30,
    archive: bool = False,
) -> dict[str, int]:
    """Чистит app/winws/crash логи. Возвращает количество удалённых файлов."""
    removed = {"app": 0, "winws": 0, "crash": 0, "archive": 0, "total": 0}
    now = datetime.now()
    app_cutoff = now - timedelta(days=max(1, keep_days))
    winws_cutoff = now - timedelta(days=max(1, winws_keep_days))
    crash_cutoff = now - timedelta(days=max(1, crash_days))
    archive_dir = directory / "archive"

    def mtime(path: Path) -> float:
        try:
            return path.stat().st_mtime
        except OSError:
            return 0.0

    # app logs
    try:
        for path in sorted(directory.glob("app-*.log"), key=mtime):
            try:
                old = datetime.fromtimestamp(path.stat().st_mtime) < app_cutoff
            except OSError:
                continue
            if old:
                if archive:
                    _archive_file(archive_dir, path)
                    removed["archive"] += 1
                else:
                    try:
                        path.unlink()
                    except OSError:
                        continue
                removed["app"] += 1
    except OSError:
        pass

    # winws logs
    try:
        files = sorted(directory.glob("winws-*.log"), key=mtime, reverse=True)
        for index, path in enumerate(files):
            try:
                stat = path.stat()
            except OSError:
                continue
            old = datetime.fromtimestamp(stat.st_mtime) < winws_cutoff
            too_big = stat.st_size > 50 * 1024 * 1024
            if index >= winws_keep or old or too_big:
                if archive and (old or too_big):
                    _archive_file(archive_dir, path)
                    removed["archive"] += 1
                else:
                    try:
                        path.unlink()
                    except OSError:
                        continue
                removed["winws"] += 1
    except OSError:
        pass

    # crash logs
    try:
        files = sorted(directory.glob("crash-*.log"), key=mtime, reverse=True)
        for index, path in enumerate(files):
            try:
                old = datetime.fromtimestamp(path.stat().st_mtime) < crash_cutoff
            except OSError:
                continue
            if index >= crash_keep or old:
                if archive:
                    _archive_file(archive_dir, path)
                    removed["archive"] += 1
                else:
                    try:
                        path.unlink()
                    except OSError:
                        continue
                removed["crash"] += 1
    except OSError:
        pass

    # total limit
    try:
        candidates = [
            path
            for pattern in ("app-*.log", "winws-*.log", "crash-*.log")
            for path in directory.glob(pattern)
            if path.is_file()
        ]
        candidates.sort(key=mtime)
        total = sum(path.stat().st_size for path in candidates)
        limit = max(1, total_mb) * 1024 * 1024
        while total > limit and len(candidates) > 1:
            oldest = candidates.pop(0)
            try:
                size = oldest.stat().st_size
                if archive:
                    _archive_file(archive_dir, oldest)
                    removed["archive"] += 1
                else:
                    oldest.unlink()
                total -= size
                removed["total"] += 1
            except OSError:
                continue
    except OSError:
        pass

    # keep no more than 6 archives
    try:
        archives = sorted(archive_dir.glob("logs-*.zip"), key=mtime, reverse=True)
        for path in archives[6:]:
            try:
                path.unlink()
            except OSError:
                pass
    except OSError:
        pass

    return removed


def directory_size(directory: Path) -> tuple[int, int]:
    """Размер папки логов и количество файлов."""
    size = 0
    count = 0
    try:
        for path in directory.rglob("*"):
            if path.is_file():
                try:
                    size += path.stat().st_size
                    count += 1
                except OSError:
                    continue
    except OSError:
        pass
    return size, count
