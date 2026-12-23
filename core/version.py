"""Версия приложения Zapret Manager."""

from __future__ import annotations

APP_NAME = "Zapret Manager"
APP_VERSION = "1.6.0.10"
APP_ID = "Flowseal.ZapretManager"


def version_tuple(value: str = APP_VERSION) -> tuple[int, ...]:
    parts: list[int] = []
    for chunk in value.split("."):
        try:
            parts.append(int(chunk))
        except ValueError:
            parts.append(0)
    return tuple(parts)
