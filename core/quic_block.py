"""Force TCP: блокировка QUIC (UDP 443) для браузеров через брандмауэр Windows.

Помогает, когда YouTube заикается из-за QUIC, который провайдер режет.
Правила создаются только для найденных браузеров и удаляются при выключении.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Callable

CREATE_NO_WINDOW = 0x08000000
RULE_PREFIX = "ZapretManager-QUIC"


def _browser_paths() -> dict[str, tuple[str, ...]]:
    local = os.environ.get("LOCALAPPDATA", "")
    return {
        "Chrome": (
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        ),
        "Edge": (
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        ),
        "Firefox": (
            r"C:\Program Files\Mozilla Firefox\firefox.exe",
            r"C:\Program Files (x86)\Mozilla Firefox\firefox.exe",
        ),
        "Brave": (
            r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
        ),
        "Opera": (
            os.path.join(local, "Programs", "Opera", "opera.exe"),
            r"C:\Program Files\Opera\opera.exe",
        ),
        "Vivaldi": (
            os.path.join(local, "Vivaldi", "Application", "vivaldi.exe"),
            r"C:\Program Files\Vivaldi\Application\vivaldi.exe",
        ),
        "Yandex": (
            os.path.join(local, "Yandex", "YandexBrowser", "Application", "browser.exe"),
        ),
    }


def detect_browsers() -> list[tuple[str, str]]:
    """Найденные браузеры: [(имя, путь)]."""
    found: list[tuple[str, str]] = []
    for name, candidates in _browser_paths().items():
        executable = next((path for path in candidates if Path(path).is_file()), None)
        if executable:
            found.append((name, executable))
    return found


def _run(arguments: list[str]) -> tuple[int, str]:
    try:
        completed = subprocess.run(
            ["netsh", "advfirewall", "firewall", *arguments],
            capture_output=True,
            timeout=20,
            creationflags=CREATE_NO_WINDOW,
        )
        output = (completed.stdout or b"") + (completed.stderr or b"")
        return completed.returncode, output.decode("cp866", errors="replace").strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return -1, str(exc)


def _delete_rules(log: Callable[[str, str], None] | None = None) -> None:
    for name in _browser_paths():
        _run(["delete", "rule", f"name={RULE_PREFIX}-{name}"])


def apply(enabled: bool, log: Callable[[str, str], None] | None = None) -> None:
    """Включает/выключает блокировку QUIC для найденных браузеров."""
    _delete_rules(log)
    if not enabled:
        if log:
            log("INFO", "Force TCP выключен: правила QUIC удалены")
        return

    found = 0
    for name, candidates in _browser_paths().items():
        executable = next((path for path in candidates if Path(path).is_file()), None)
        if executable is None:
            continue
        found += 1
        rule = f"{RULE_PREFIX}-{name}"
        code, output = _run(
            [
                "add",
                "rule",
                f"name={rule}",
                "dir=out",
                "action=block",
                "protocol=UDP",
                "remoteport=443",
                f"program={executable}",
                "enable=yes",
                "profile=any",
            ]
        )
        if log:
            if code == 0:
                log("INFO", f"Force TCP: QUIC (UDP 443) заблокирован для {name}")
            else:
                log("WARN", f"Force TCP: не удалось для {name}: {output[:140]}")
    if log and found == 0:
        log("WARN", "Force TCP: установленные браузеры не найдены")
