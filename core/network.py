"""Определение текущей сети (для отдельной истории стратегий) и системные метрики."""

from __future__ import annotations

import ctypes
import os
import re
import subprocess
import threading
import time
from ctypes import wintypes

CREATE_NO_WINDOW = 0x08000000

_net_lock = threading.Lock()
_net_cache: tuple[float, str] = (0.0, "")
_NET_TTL = 120.0

_GW_RE = re.compile(r"(?:Default Gateway|Основной шлюз)[^\n]*?:\s*([0-9]{1,3}(?:\.[0-9]{1,3}){3})")


def current_network_key(force: bool = False) -> str:
    """Ключ сети: основной шлюз IPv4 + подсеть (ipconfig, кэш 2 мин)."""
    global _net_cache
    with _net_lock:
        cached_at, value = _net_cache
        if not force and value and time.monotonic() - cached_at < _NET_TTL:
            return value
    key = "unknown"
    try:
        completed = subprocess.run(
            ["ipconfig"],
            capture_output=True,
            timeout=8,
            creationflags=CREATE_NO_WINDOW,
        )
        raw = (completed.stdout or b"").decode("cp866", errors="replace")
        if not raw or "\ufffd" in raw[:2000]:
            raw = (completed.stdout or b"").decode("oem", errors="replace")
        matches = _GW_RE.findall(raw)
        if matches:
            key = matches[0]
        # Добавляем первые октеты локального IPv4, чтобы различать сети с тем же шлюзом.
        ipv4 = re.search(r"(?:IPv4|IP-адрес)[^\n]*?:\s*([0-9]{1,3}(?:\.[0-9]{1,3}){3})", raw)
        if ipv4:
            key += "@" + ipv4.group(1).rsplit(".", 1)[0]
    except (OSError, subprocess.SubprocessError):
        pass
    with _net_lock:
        _net_cache = (time.monotonic(), key)
    return key


class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
        ("PrivateUsage", ctypes.c_size_t),
    ]


_cpu_lock = threading.Lock()
_cpu_prev: tuple[int, int] | None = None  # (process 100ns, time 100ns)


def process_stats() -> dict[str, float | int]:
    """Память (МБ) и загрузка CPU (%) текущего процесса — реальные измерения."""
    result: dict[str, float | int] = {"ram_mb": 0.0, "cpu_percent": 0.0, "threads": 0}
    try:
        result["threads"] = threading.active_count()
    except Exception:  # noqa: BLE001
        pass
    if os.name != "nt":
        return result
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        handle = kernel32.GetCurrentProcess()
        counters = _PROCESS_MEMORY_COUNTERS()
        counters.cb = ctypes.sizeof(counters)
        if psapi.GetProcessMemoryInfo(
            wintypes.HANDLE(handle), ctypes.byref(counters), counters.cb
        ):
            result["ram_mb"] = round(counters.WorkingSetSize / (1024 * 1024), 1)
        creation, exit_, kernel, user = (wintypes.FILETIME() for _ in range(4))
        if kernel32.GetProcessTimes(
            wintypes.HANDLE(handle),
            ctypes.byref(creation),
            ctypes.byref(exit_),
            ctypes.byref(kernel),
            ctypes.byref(user),
        ):
            proc_time = (
                (kernel.dwHighDateTime << 32) + kernel.dwLowDateTime
                + (user.dwHighDateTime << 32) + user.dwLowDateTime
            )
            idle, ktime, utime = (wintypes.FILETIME() for _ in range(3))
            if kernel32.GetSystemTimes(
                ctypes.byref(idle), ctypes.byref(ktime), ctypes.byref(utime)
            ):
                sys_time = (
                    (ktime.dwHighDateTime << 32) + ktime.dwLowDateTime
                    + (utime.dwHighDateTime << 32) + utime.dwLowDateTime
                )
                now = time.monotonic()
                with _cpu_lock:
                    global _cpu_prev
                    prev = _cpu_prev
                    _cpu_prev = (proc_time, sys_time)
                if prev is not None:
                    dt_proc = proc_time - prev[0]
                    dt_sys = sys_time - prev[1]
                    cpus = os.cpu_count() or 1
                    if dt_sys > 0:
                        result["cpu_percent"] = round(
                            max(0.0, min(100.0, 100.0 * dt_proc / (dt_sys * cpus))), 2
                        )
                result["_mono"] = now  # type: ignore[assignment]
    except Exception:  # noqa: BLE001
        pass
    return result
