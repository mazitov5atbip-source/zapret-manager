"""Автозапуск через Планировщик заданий с наивысшими правами (без окна UAC)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

TASK_NAME = "ZapretManager"
CREATE_NO_WINDOW = 0x08000000


def _run(args: list[str], timeout: float = 20.0) -> tuple[int, str]:
    try:
        completed = subprocess.run(
            args,
            capture_output=True,
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
        output = (completed.stdout or b"") + (completed.stderr or b"")
        return completed.returncode, output.decode("cp866", errors="replace").strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return -1, str(exc)


def executable_path() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve()
    return (Path(__file__).resolve().parent.parent / "app.py").resolve()


def _command_line() -> str:
    if getattr(sys, "frozen", False):
        return f'"{executable_path()}" --autostart'
    python = Path(sys.executable).resolve()
    return f'"{python}" "{executable_path()}" --autostart'


def is_enabled() -> bool:
    code, _ = _run(["schtasks", "/Query", "/TN", TASK_NAME])
    return code == 0


def enable() -> tuple[bool, str]:
    """Создаёт задачу ONLOGON с /RL HIGHEST — запуск без UAC при входе в систему."""
    command = _command_line()
    code, output = _run(
        [
            "schtasks",
            "/Create",
            "/TN",
            TASK_NAME,
            "/TR",
            command,
            "/SC",
            "ONLOGON",
            "/RL",
            "HIGHEST",
            "/DELAY",
            "0000:15",
            "/F",
        ]
    )
    if code == 0:
        return True, "Автозапуск включён (Планировщик заданий, наивысшие права)"
    # Запасной вариант: задача от имени текущего пользователя.
    code2, output2 = _run(
        [
            "schtasks",
            "/Create",
            "/TN",
            TASK_NAME,
            "/TR",
            command,
            "/SC",
            "ONLOGON",
            "/RL",
            "HIGHEST",
            "/F",
        ]
    )
    if code2 == 0:
        return True, "Автозапуск включён (без задержки)"
    return False, (output or output2 or "schtasks завершился с ошибкой")


def disable() -> tuple[bool, str]:
    if not is_enabled():
        return True, "Автозапуск уже выключен"
    code, output = _run(["schtasks", "/Delete", "/TN", TASK_NAME, "/F"])
    if code == 0:
        return True, "Автозапуск выключен"
    return False, output or "Не удалось удалить задачу"


def status_text() -> str:
    return "включён" if is_enabled() else "выключен"
