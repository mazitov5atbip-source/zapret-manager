"""Автозапуск через Планировщик заданий с наивысшими правами (без окна UAC)."""

from __future__ import annotations

import re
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
        raw = (completed.stdout or b"") + (completed.stderr or b"")
        if raw.startswith(b"\xff\xfe"):
            text = raw.decode("utf-16", errors="replace")
        elif raw.startswith(b"\xef\xbb\xbf"):
            text = raw.decode("utf-8-sig", errors="replace")
        else:
            text = raw.decode("cp866", errors="replace")
        return completed.returncode, text.strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return -1, str(exc)


def _normalize(command: str) -> str:
    text = command.strip().replace('"', "").replace("/", "\\")
    text = re.sub(r"\s+", " ", text)
    return text.casefold()


def current_target() -> str:
    code, output = _run(["schtasks", "/Query", "/TN", TASK_NAME, "/XML"], timeout=15)
    if code != 0:
        return ""
    command = re.search(r"<Command>(.*?)</Command>", output, re.S)
    arguments = re.search(r"<Arguments>(.*?)</Arguments>", output, re.S)
    if not command:
        return ""
    parts = [command.group(1)]
    if arguments:
        parts.append(arguments.group(1))
    return " ".join(parts)


def is_current() -> bool:
    """Совпадает ли задача с текущим путём exe (после переезда/обновления)."""
    if not is_enabled():
        return False
    target = current_target()
    if not target:
        return False
    return _normalize(target) == _normalize(_command_line())


def repair_if_needed() -> tuple[bool, str]:
    """Пересоздаёт задачу, если она указывает на старый путь."""
    if is_current():
        return True, "Автозапуск актуален"
    return enable()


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
