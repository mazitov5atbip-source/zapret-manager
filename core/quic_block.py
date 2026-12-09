"""Force TCP: отключение QUIC (UDP 443) для браузеров.

Для Chromium-браузеров используется политика QuicAllowed=0 — браузер сразу
идёт по TCP, без «чёрной дыры» и таймаутов. Для Firefox остаётся правило
брандмауэра. Всё снимается при выключении.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Callable

CREATE_NO_WINDOW = 0x08000000
RULE_PREFIX = "ZapretManager-QUIC"

# Chromium-браузеры понимают политику QuicAllowed через реестр.
_POLICY_KEYS = {
    "Chrome": r"SOFTWARE\Policies\Google\Chrome",
    "Edge": r"SOFTWARE\Policies\Microsoft\Edge",
    "Brave": r"SOFTWARE\Policies\BraveSoftware\Brave",
    "Vivaldi": r"SOFTWARE\Policies\Vivaldi",
    "Opera": r"SOFTWARE\Policies\Opera Software\Opera",
    "Yandex": r"SOFTWARE\Policies\YandexBrowser",
}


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


def _installed(name: str) -> bool:
    return any(Path(path).is_file() for path in _browser_paths().get(name, ()))


def _delete_rules(log: Callable[[str, str], None] | None = None) -> None:
    for name in _browser_paths():
        _run(["delete", "rule", f"name={RULE_PREFIX}-{name}"])


def _set_policy(key: str, enabled: bool) -> bool:
    try:
        import winreg
    except ImportError:
        return False
    try:
        with winreg.CreateKeyEx(
            winreg.HKEY_LOCAL_MACHINE, key, 0, winreg.KEY_SET_VALUE
        ) as handle:
            if enabled:
                winreg.SetValueEx(handle, "QuicAllowed", 0, winreg.REG_DWORD, 0)
            else:
                try:
                    winreg.DeleteValue(handle, "QuicAllowed")
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        return False


def _apply_policy(enabled: bool, log: Callable[[str, str], None] | None = None) -> None:
    """Включает/выключает QUIC через политику Chromium-браузеров."""
    applied: list[str] = []
    failed: list[str] = []
    for name, key in _POLICY_KEYS.items():
        # При включении трогаем только установленные браузеры,
        # при выключении чистим все ключи.
        if enabled and not _installed(name):
            continue
        if _set_policy(key, enabled):
            applied.append(name)
        elif enabled:
            failed.append(name)
    if log:
        if failed:
            log(
                "WARN",
                "Force TCP: политика QUIC не применена для "
                + ", ".join(failed)
                + " (нужны права администратора)",
            )
        if applied and enabled:
            log(
                "INFO",
                "Force TCP: QuicAllowed=0 для "
                + ", ".join(applied)
                + ". Перезапустите браузер.",
            )


def apply(enabled: bool, log: Callable[[str, str], None] | None = None) -> None:
    """Включает/выключает обход QUIC для браузеров."""
    _delete_rules(log)
    _apply_policy(enabled, log)
    if not enabled:
        if log:
            log("INFO", "Force TCP выключен: политика QUIC снята")
        return

    # Firefox не умеет QuicAllowed через реестр — для него правило брандмауэра.
    for name, candidates in _browser_paths().items():
        if name in _POLICY_KEYS:
            continue
        executable = next((path for path in candidates if Path(path).is_file()), None)
        if executable is None:
            continue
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
