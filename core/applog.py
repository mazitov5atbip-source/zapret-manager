"""Файловый лог приложения с суточной ротацией."""

from __future__ import annotations

import threading
from datetime import datetime, timedelta
from pathlib import Path

_LEVELS = {"DEBUG": 10, "INFO": 20, "WARN": 30, "ERROR": 40}


class FileLogger:
    def __init__(self, directory: Path, keep_days: int = 14) -> None:
        self.directory = directory
        self.keep_days = keep_days
        self._lock = threading.Lock()
        self._date = ""
        self._handle = None
        self._prune()

    def _prune(self) -> None:
        cutoff = datetime.now() - timedelta(days=self.keep_days)
        try:
            for path in self.directory.glob("app-*.log"):
                try:
                    if datetime.fromtimestamp(path.stat().st_mtime) < cutoff:
                        path.unlink()
                except OSError:
                    continue
        except OSError:
            pass

    def _handle_for_today(self):
        today = datetime.now().strftime("%Y-%m-%d")
        if self._handle is not None and self._date == today:
            return self._handle
        if self._handle is not None:
            try:
                self._handle.close()
            except OSError:
                pass
        self._date = today
        path = self.directory / f"app-{today}.log"
        self._handle = open(path, "a", encoding="utf-8", newline="\n")  # noqa: SIM115
        return self._handle

    def write(self, level: str, message: str) -> str:
        level = level.upper() if level.upper() in _LEVELS else "INFO"
        stamp = datetime.now().strftime("%H:%M:%S")
        line = f"[{stamp}] {level:<5} {message}"
        with self._lock:
            try:
                handle = self._handle_for_today()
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
