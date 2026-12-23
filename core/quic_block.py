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


def _set_policy(key: str, enabled: bool) -> tuple[bool, bool]:
    """Возвращает (успех, значение реально изменилось)."""
    try:
        import winreg
    except ImportError:
        return False, False
    try:
        with winreg.CreateKeyEx(
            winreg.HKEY_LOCAL_MACHINE,
            key,
            0,
            winreg.KEY_READ | winreg.KEY_SET_VALUE,
        ) as handle:
            try:
                current = winreg.QueryValueEx(handle, "QuicAllowed")[0]
            except FileNotFoundError:
                current = None
            if enabled:
                winreg.SetValueEx(handle, "QuicAllowed", 0, winreg.REG_DWORD, 0)
                return True, current != 0
            if current is None:
                return True, False
            winreg.DeleteValue(handle, "QuicAllowed")
            return True, True
    except OSError:
        return False, False


def _apply_policy(enabled: bool, log: Callable[[str, str], None] | None = None) -> None:
    """Включает/выключает QUIC через политику Chromium-браузеров."""
    changed: list[str] = []
    unchanged: list[str] = []
    failed: list[str] = []
    for name, key in _POLICY_KEYS.items():
        # При включении трогаем только установленные браузеры,
        # при выключении чистим все ключи.
        if enabled and not _installed(name):
            continue
        ok, was_changed = _set_policy(key, enabled)
        if ok:
            (changed if was_changed else unchanged).append(name)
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
        if enabled:
            if changed:
                log(
                    "INFO",
                    "Force TCP: QuicAllowed=0 для "
                    + ", ".join(changed)
                    + ". Перезапустите браузер.",
                )
            if unchanged:
                log(
                    "DEBUG",
                    "Force TCP: QuicAllowed=0 уже установлен для "
                    + ", ".join(unchanged),
                )


def _rule_exists(name: str) -> bool:
    code, _output = _run(["show", "rule", f"name={name}"])
    return code == 0


def apply(enabled: bool, log: Callable[[str, str], None] | None = None) -> None:
    """Включает/выключает обход QUIC для браузеров."""
    if not enabled:
        _delete_rules(log)
        _apply_policy(False, log)
        if log:
            log("INFO", "Force TCP выключен: политика QUIC снята")
        return

    _apply_policy(True, log)

    # Firefox не умеет QuicAllowed через реестр — для него правило брандмауэра.
    for name, candidates in _browser_paths().items():
        if name in _POLICY_KEYS:
            continue
        executable = next((path for path in candidates if Path(path).is_file()), None)
        if executable is None:
            continue
        rule = f"{RULE_PREFIX}-{name}"
        if _rule_exists(rule):
            if log:
                log("DEBUG", f"Force TCP: правило QUIC для {name} уже включено")
            continue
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
