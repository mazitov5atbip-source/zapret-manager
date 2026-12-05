# -*- coding: utf-8 -*-
import os
import time
from pathlib import Path

from core.applog import FileLogger, directory_size, prune_logs


def test_logger_rotates_by_size(tmp_path: Path) -> None:
    logger = FileLogger(tmp_path, max_bytes=1024 * 1024, level="DEBUG")
    for index in range(30000):
        logger.write("INFO", f"line {index} " + "x" * 40)
    logger.close()
    assert (tmp_path / f"app-{time.strftime('%Y-%m-%d')}.log").is_file()
    assert list(tmp_path.glob("app-*.1.log"))


def test_logger_filters_level(tmp_path: Path) -> None:
    logger = FileLogger(tmp_path, level="WARN")
    logger.write("DEBUG", "debug message")
    logger.write("INFO", "info message")
    logger.write("WARN", "warn message")
    logger.close()
    text = next(tmp_path.glob("app-*.log")).read_text(encoding="utf-8")
    assert "warn message" in text
    assert "debug message" not in text
    assert "info message" not in text


def test_prune_old_and_crash(tmp_path: Path) -> None:
    old = tmp_path / "app-2020-01-01.log"
    old.write_text("old", encoding="utf-8")
    os.utime(old, (time.time() - 400 * 86400,) * 2)
    crash = tmp_path / "crash-old.log"
    crash.write_text("crash", encoding="utf-8")
    os.utime(crash, (time.time() - 100 * 86400,) * 2)
    prune_logs(tmp_path, keep_days=14, crash_days=30)
    assert not old.exists()
    assert not crash.exists()


def test_directory_size(tmp_path: Path) -> None:
    (tmp_path / "a.log").write_text("12345", encoding="utf-8")
    size, count = directory_size(tmp_path)
    assert size == 5
    assert count == 1
