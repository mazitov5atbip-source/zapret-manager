"""Сбор диагностического архива для отправки разработчику."""

from __future__ import annotations

import json
import os
import platform
import re
import sys
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from . import paths, probes
from .version import APP_NAME, APP_VERSION


def _redact_text(text: str) -> str:
    home = str(Path.home())
    if home:
        text = text.replace(home, "%USERPROFILE%")
    user = os.environ.get("USERNAME") or ""
    if user and len(user) >= 3:
        text = text.replace(user, "<user>")
    return text


def _redact_value(value: Any) -> Any:
    if isinstance(value, str):
        return _redact_text(value)
    if isinstance(value, list):
        return [_redact_value(item) for item in value]
    if isinstance(value, dict):
        return {key: _redact_value(item) for key, item in value.items()}
    return value


def _recent(directory: Path, pattern: str, limit: int, days: int) -> list[Path]:
    cutoff = datetime.now() - timedelta(days=max(1, days))
    try:
        files = [
            path
            for path in directory.glob(pattern)
            if path.is_file()
            and datetime.fromtimestamp(path.stat().st_mtime) >= cutoff
        ]
    except OSError:
        return []
    files.sort(key=lambda path: path.stat().st_mtime, reverse=True)
    return files[:limit]


def build_diagnostics(
    destination: Path,
    config_path: Path,
    zapret_root: Path | None,
    strategies: list[Any],
    zapret_version: str = "",
) -> Path:
    """Создаёт zip с логами, конфигом без секретов и системной информацией."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    logs = paths.logs_dir()
    with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in _recent(logs, "app-*.log", 7, 7):
            zf.write(path, arcname=f"logs/{path.name}")
        for path in _recent(logs, "winws-*.log", 20, 7):
            zf.write(path, arcname=f"logs/{path.name}")
        for path in _recent(logs, "crash-*.log", 5, 30):
            zf.write(path, arcname=f"logs/{path.name}")

        config_data: dict[str, Any] = {}
        try:
            config_data = json.loads(config_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            pass
        config_data.pop("telegram_proxy", None)
        if isinstance(config_data.get("settings"), dict):
            config_data["settings"].pop("telegram_proxy", None)
        zf.writestr(
            "config-redacted.json",
            json.dumps(_redact_value(config_data), ensure_ascii=False, indent=2),
        )

        base = probes.base_internet_ok(timeout=3.0)
        report_text = f"Интернет: {'есть' if base else 'НЕТ'}"
        if base:
            try:
                report = probes.check_targets(zapret_root, timeout=4.0, full=True)
                report_text += "\n" + report.summary()
                for item in report.results:
                    report_text += (
                        f"\n{item.name}: {'OK' if item.ok else 'FAIL'} "
                        f"{item.ms or '-'} мс {item.error}"
                    )
            except Exception as exc:  # noqa: BLE001
                report_text += f"\nОшибка проверки: {exc}"
        zf.writestr("selftest.txt", _redact_text(report_text))

        lines = [
            f"{APP_NAME} {APP_VERSION}",
            f"Windows: {platform.platform()}",
            f"Python: {sys.version.split()[0]}",
            f"{'exe' if getattr(sys, 'frozen', False) else 'source'}",
            f"zapret root: {zapret_root or 'не найдена'}",
            f"zapret version: {zapret_version or 'неизвестно'}",
            f"strategies: {len(strategies)}",
            f"logs: {logs}",
            "",
        ]
        try:
            from . import bcu

            lines.append(f"BCU: {bcu.find_executable() or 'нет'}")
        except Exception:  # noqa: BLE001
            pass
        zf.writestr("system.txt", _redact_text("\n".join(lines)))

        strategy_lines: list[str] = []
        for strategy in strategies:
            warnings = "; ".join(getattr(strategy, "warnings", ()) or ())
            strategy_lines.append(
                f"{getattr(strategy, 'name', '?')} | "
                f"{getattr(strategy, 'exe_name', 'winws.exe')} | "
                f"{len(getattr(strategy, 'args', ()))} арг. | {warnings}"
            )
        zf.writestr(
            "strategies.txt",
            _redact_text("\n".join(strategy_lines)),
        )
    return destination
