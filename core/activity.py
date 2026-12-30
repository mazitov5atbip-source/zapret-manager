"""Защита активного соединения: не трогать обход во время игры/голоса/стрима.

Используются только достоверные локальные признаки: полноэкранный режим и
активно используемый микрофон Discord (журнал Windows CapabilityAccessManager),
а также ручной переключатель пользователя.
"""

from __future__ import annotations

from . import conflicts


def _discord_microphone_active() -> bool:
    try:
        import winreg
    except ImportError:
        return False
    base = (
        r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager"
        r"\ConsentStore\microphone\NonPackaged"
    )
    active = False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, base, 0, winreg.KEY_READ) as root:
            index = 0
            while True:
                try:
                    sub = winreg.EnumKey(root, index)
                except OSError:
                    break
                index += 1
                if "discord" not in sub.lower():
                    continue
                try:
                    with winreg.OpenKey(root, sub, 0, winreg.KEY_READ) as key:
                        start = int(winreg.QueryValueEx(key, "LastUsedTimeStart")[0])
                        stop = int(winreg.QueryValueEx(key, "LastUsedTimeStop")[0])
                    if start > stop:
                        active = True
                except (OSError, ValueError):
                    continue
    except OSError:
        return False
    return active


def detect(manual: bool = False) -> dict[str, object]:
    """Возвращает {protected, reasons, manual}."""
    reasons: list[str] = []
    if manual:
        reasons.append("ручная защита включена")
    if conflicts.is_fullscreen():
        reasons.append("полноэкранная игра/приложение")
    if _discord_microphone_active():
        reasons.append("активный микрофон Discord (голосовой чат)")
    return {"protected": bool(reasons), "reasons": reasons, "manual": bool(manual)}


def describe(status: dict[str, object]) -> str:
    reasons = status.get("reasons") or []
    if not reasons:
        return "защита не активна"
    return "; ".join(str(item) for item in reasons)
