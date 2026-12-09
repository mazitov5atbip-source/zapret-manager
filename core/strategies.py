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
    validation_errors: tuple[str, ...] = ()

    @property
    def valid(self) -> bool:
        return not self.validation_errors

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


def _youtube_ws(root: Path) -> tuple[str, str]:
    """Параметры YouTube WS из utils/youtube_ws.enabled (как в service.bat)."""
    path = root / "utils" / "youtube_ws.enabled"
    mode = ""
    if path.is_file():
        try:
            for line in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
                key, _, value = line.partition("=")
                if key.strip().lower() == "mode":
                    mode = value.strip().lower()
                    break
        except OSError:
            pass
    # service.bat при отсутствии файла включает ws-disorder по умолчанию.
    # «Авто (по zapret)» должно повторять это поведение, а не отключать WS.
    if not path.is_file() or mode in ("", "auto"):
        mode = "ws-disorder"
    actions = {
        "ws-fake": (
            "--lua-desync=fake:blob=gz:tcp_seq=-10000:tcp_ack=-66000:"
            "ip_id=zero:repeats=5 "
            "--lua-desync=multidisorder:pos=1,midsld:ip_id=zero"
        ),
        "ws-disorder": "--lua-desync=multidisorder:pos=1,midsld-1:ip_id=zero",
        "ws-disorder2": (
            "--lua-desync=multidisorder:pos=1,sld+2,midsld+2,endhost-3:ip_id=zero"
        ),
    }
    selected = actions.get(mode)
    if selected is None:
        return "", ""
    lua = root / "lua"
    options = (
        "--wf-tcp-empty=1 --ipcache-hostname=1 "
        f'--lua-init=@"{lua / "wssize-compensate.lua"}" '
        f'--lua-init=@"{lua / "wssize-retry.lua"}"'
    )
    if mode == "ws-fake":
        options += " --blob=gz:0x00000000"
    profile = (
        "--name=GooglevideoWS --filter-tcp=443 --hostlist-domains=googlevideo.com "
        "--payload=all --in-range=-s1 --lua-desync=wssize_first_retry "
        "--lua-desync=wssize_compensate --in-range=x "
        "--lua-desync=wssize:wsize=1:scale=1 --payload=tls_client_hello "
        f"{selected} --new"
    )
    return options, profile


def _expand(text: str, root: Path) -> tuple[str, list[str]]:
    warnings: list[str] = []
    bin_dir = root / "bin"
    lists_dir = root / "lists"
    tcp, udp = _load_game_filter(root)
    ws_options, ws_profile = _youtube_ws(root)

    values = {
        "BIN": str(bin_dir) + os.sep,
        "LISTS": str(lists_dir) + os.sep,
        "LUA": str(root / "lua") + os.sep,
        "GameFilterTCP": tcp,
        "GameFilterUDP": udp,
        "GameFilter": tcp,
        "YoutubeWSOptions": ws_options,
        "YoutubeWSProfile": ws_profile,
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


def _validate_strategy(
    args: list[str], root: Path, exe_name: str
) -> tuple[str, ...]:
    errors: list[str] = []
    executable = root / "bin" / exe_name
    if not executable.is_file():
        errors.append(f"нет файла {executable}")
    for arg in args:
        lowered = arg.lower()
        if lowered.startswith("--lua-init="):
            value = arg.split("=", 1)[1].lstrip("@").strip('"')
            looks_like_file = (
                value.lower().endswith(".lua")
                or "\\" in value
                or "/" in value
            )
            if looks_like_file and value and not Path(value).is_file():
                errors.append(f"нет Lua-файла: {value}")
            continue
        if not lowered.startswith(
            (
                "--dpi-desync-fake-",
                "--dpi-desync-split-",
            )
        ):
            continue
        if "=" not in arg:
            continue
        value = arg.split("=", 1)[1].strip('"')
        if not value or value.lower().startswith("0x"):
            continue
        if not any(separator in value for separator in ("\\", "/", ":")):
            continue
        if not Path(value).is_file():
            errors.append(f"нет файла: {value}")
    return tuple(dict.fromkeys(errors))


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
        validation_errors=_validate_strategy(cleaned, root, exe_name),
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
