"""Парсер стратегий из general*.bat.

Баты не запускаются. Из каждого файла извлекается командная строка winws.exe,
раскрываются переменные %BIN%, %LISTS%, %GameFilterTCP%, %GameFilterUDP%,
после чего строка разбирается на аргументы по правилам Windows CRT.
"""

from __future__ import annotations

import ctypes
import os
import re
from dataclasses import dataclass
from pathlib import Path

_WINWS = "winws.exe"
_WINWS_RE = re.compile(r"winws2?\.exe", re.IGNORECASE)
_VAR_RE = re.compile(r"%([A-Za-z_][A-Za-z0-9_]*)%")
_UNRESOLVED_RE = re.compile(r"%.+?%")
_NATURAL_RE = re.compile(r"(\d+)")


@dataclass(frozen=True)
class Strategy:
    name: str  # имя без .bat — для UI
    filename: str  # полное имя файла — ключ в config.json
    source: Path
    args: tuple[str, ...]
    exe_name: str = "winws.exe"
    warnings: tuple[str, ...] = ()

    @property
    def key(self) -> str:
        return self.filename

    def preview(self) -> str:
        return " ".join(self.args)


def _decode(data: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "cp1251", "cp866"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1", errors="replace")


def _logical_lines(text: str) -> list[str]:
    """Склеивает строки, заканчивающиеся символом ^ (перенос в cmd)."""
    result: list[str] = []
    buffer: str | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("::"):
            continue
        buffer = line if buffer is None else f"{buffer} {line}"
        if buffer.endswith("^") and not buffer.endswith("^^"):
            buffer = buffer[:-1] + " "
            continue
        result.append(buffer)
        buffer = None
    if buffer:
        result.append(buffer)
    return result


def _split_windows_args(command: str) -> list[str]:
    """Разбор командной строки как это делает CRT (CommandLineToArgvW)."""
    try:
        shell32 = ctypes.windll.shell32
        kernel32 = ctypes.windll.kernel32
        shell32.CommandLineToArgvW.argtypes = [
            ctypes.c_wchar_p,
            ctypes.POINTER(ctypes.c_int),
        ]
        shell32.CommandLineToArgvW.restype = ctypes.POINTER(ctypes.c_wchar_p)
        argc = ctypes.c_int(0)
        argv = shell32.CommandLineToArgvW(command, ctypes.byref(argc))
        if not argv:
            raise OSError("CommandLineToArgvW failed")
        try:
            return [argv[i] for i in range(argc.value)]
        finally:
            kernel32.LocalFree(argv)
    except Exception:
        # Резервный разбор: кавычки и пробелы.
        args: list[str] = []
        current: list[str] = []
        in_quotes = False
        for ch in command:
            if ch == '"':
                in_quotes = not in_quotes
            elif ch.isspace() and not in_quotes:
                if current:
                    args.append("".join(current))
                    current = []
            else:
                current.append(ch)
        if current:
            args.append("".join(current))
        return args


def _load_game_filter(root: Path) -> tuple[str, str]:
    """Повторяет логику service.bat: game_filter.enabled -> порты TCP/UDP."""
    flag = root / "utils" / "game_filter.enabled"
    default = ("12", "12")
    if not flag.is_file():
        return default

    ranges: dict[str, str] = {}
    mode = "disabled"
    try:
        for line in _decode(flag.read_bytes()).splitlines():
            if "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip().lower()
            value = value.strip().replace(" ", "")
            if key == "mode":
                mode = value.lower()
            elif key in ("tcp", "udp"):
                ranges[key] = value
    except OSError:
        return default

    def valid(value: str | None) -> bool:
        if not value:
            return False
        for item in value.split(","):
            parts = item.split("-", 1)
            try:
                nums = [int(p) for p in parts if p != ""]
            except ValueError:
                return False
            if not nums or any(n < 1 or n > 65535 for n in nums):
                return False
        return True

    if mode in ("all", "tcp") and valid(ranges.get("tcp")):
        tcp = ranges["tcp"]
    else:
        tcp = default[0]
    if mode in ("all", "udp") and valid(ranges.get("udp")):
        udp = ranges["udp"]
    else:
        udp = default[1]
    return tcp, udp


def _expand(text: str, root: Path) -> tuple[str, list[str]]:
    warnings: list[str] = []
    bin_dir = root / "bin"
    lists_dir = root / "lists"
    tcp, udp = _load_game_filter(root)

    values = {
        "BIN": str(bin_dir) + os.sep,
        "LISTS": str(lists_dir) + os.sep,
        "GameFilterTCP": tcp,
        "GameFilterUDP": udp,
        "GameFilter": tcp,
        "ROOT": str(root) + os.sep,
    }

    text = text.replace("%~dp0", str(root) + os.sep)

    def replace_var(match: re.Match[str]) -> str:
        name = match.group(1)
        if name in values:
            return values[name]
        warnings.append(f"неизвестная переменная %{name}%")
        return ""

    return _VAR_RE.sub(replace_var, text), warnings


def _extract_command(text: str) -> tuple[str, str] | None:
    for line in _logical_lines(text):
        lowered = line.lower()
        match = _WINWS_RE.search(line)
        if not match:
            continue
        if lowered.startswith("echo") or lowered.startswith("rem "):
            continue
        return line[match.end() :], match.group(0).lower()
    return None


def parse_strategy_file(path: Path, root: Path) -> Strategy | None:
    try:
        text = _decode(path.read_bytes())
    except OSError:
        return None

    found = _extract_command(text)
    if not found:
        return None
    command, exe_name = found

    # После "winws.exe" остаётся закрывающая кавычка пути к exe: "%BIN%winws.exe"
    command = command.lstrip()
    if command.startswith('"'):
        command = command[1:].lstrip()

    command, warnings = _expand(command, root)
    args = [arg for arg in _split_windows_args(command) if arg and arg != "^"]
    args = [arg for arg in args if arg.lower() not in ("/min", "start")]

    cleaned: list[str] = []
    for arg in args:
        if _UNRESOLVED_RE.search(arg):
            warnings.append(f"пропущен аргумент с неизвестной переменной: {arg}")
            continue
        cleaned.append(arg)

    if not any(arg.lower().startswith(("--wf-tcp", "--wf-udp")) for arg in cleaned):
        warnings.append("в командной строке нет --wf-tcp/--wf-udp")
    if not any(arg.startswith("--filter") for arg in cleaned):
        warnings.append("в командной строке нет фильтров --filter-*")

    if not cleaned:
        return None

    return Strategy(
        name=path.stem,
        filename=path.name,
        source=path,
        args=tuple(cleaned),
        exe_name=exe_name,
        warnings=tuple(dict.fromkeys(warnings)),
    )


def _natural_key(name: str) -> list[object]:
    parts: list[object] = []
    for chunk in _NATURAL_RE.split(name.lower()):
        parts.append(int(chunk) if chunk.isdigit() else chunk)
    return parts


def scan_strategies(root: Path) -> tuple[list[Strategy], list[str]]:
    """Возвращает (стратегии, предупреждения)."""
    strategies: list[Strategy] = []
    warnings: list[str] = []
    try:
        files = sorted(root.glob("general*.bat"), key=lambda p: _natural_key(p.name))
    except OSError as exc:
        return [], [f"не удалось прочитать папку {root}: {exc}"]

    for path in files:
        try:
            strategy = parse_strategy_file(path, root)
        except Exception as exc:  # noqa: BLE001 — один битый файл не должен ронять скан
            warnings.append(f"{path.name}: ошибка разбора ({exc})")
            continue
        if strategy is None:
            warnings.append(f"{path.name}: не найдена команда winws.exe")
            continue
        for warning in strategy.warnings:
            warnings.append(f"{path.name}: {warning}")
        strategies.append(strategy)

    if not strategies:
        warnings.append("не найдено ни одной usable-стратегии general*.bat")
    return strategies, warnings
