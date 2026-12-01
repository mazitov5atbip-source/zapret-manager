"""Поиск конфликтующих VPN/TUN и проверка полноэкранного режима."""

from __future__ import annotations

import ctypes
import re
import subprocess

from .winws import list_processes

CREATE_NO_WINDOW = 0x08000000

ADAPTER_RE = re.compile(
    r"singbox|sing-tun|wintun|warp|hiddify|openvpn|\btap\b|\btun\b|wireguard|amnezia",
    re.IGNORECASE,
)
PROCESS_RE = re.compile(
    r"sing-box|xray|hiddify|warp-svc|openvpn|wireguard",
    re.IGNORECASE,
)
SERVICE_RE = re.compile(
    r"^(zapret|wireguard|openvpn|warp-svc|sing-box)", re.IGNORECASE
)


def _powershell(script: str, timeout: float = 12.0) -> list[str]:
    try:
        completed = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                script,
            ],
            capture_output=True,
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
        text = (completed.stdout or b"").decode("utf-8", errors="replace")
        return [line.strip() for line in text.splitlines() if line.strip()]
    except (OSError, subprocess.TimeoutExpired):
        return []


def detect() -> list[tuple[str, str]]:
    """Возвращает [(level, message)]: level = 'warn' | 'info'."""
    messages: list[tuple[str, str]] = []

    script = (
        "Get-NetAdapter -IncludeHidden -ErrorAction SilentlyContinue | "
        "Where-Object { $_.Status -eq 'Up' } | "
        "ForEach-Object { 'adapter|' + $_.Name + '|' + $_.InterfaceDescription }; "
        "Get-Service -ErrorAction SilentlyContinue | "
        "Where-Object { $_.Status -eq 'Running' } | "
        "ForEach-Object { 'service|' + $_.Name + '|' + $_.DisplayName }"
    )
    for line in _powershell(script):
        parts = line.split("|", 2)
        if len(parts) < 2:
            continue
        kind, name = parts[0], parts[1]
        description = parts[2] if len(parts) > 2 else ""
        if kind == "adapter" and ADAPTER_RE.search(name + " " + description):
            messages.append(
                ("warn", f"активный туннель/VPN: «{name}» ({description})")
            )
        elif kind == "service" and SERVICE_RE.search(name):
            messages.append(("warn", f"запущена служба «{name}»"))

    seen = {message for _, message in messages}
    for process in list_processes():
        if process.name.lower().endswith(".exe"):
            base = process.name[:-4]
        else:
            base = process.name
        if PROCESS_RE.search(base):
            message = f"запущен процесс {process.name} (PID {process.pid})"
            if message not in seen:
                seen.add(message)
                messages.append(("warn", message))
    return messages


def is_fullscreen() -> bool:
    """True, если активно полноэкранное приложение/игра."""
    try:
        state = ctypes.windll.shell32.SHQueryUserNotificationState()
        # 3 = D3D fullscreen, 4 = presentation mode
        return state in (3, 4)
    except Exception:  # noqa: BLE001
        return False
