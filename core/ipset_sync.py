"""Автообновление списка IPSet (``lists/ipset-all.txt``) из Flowseal.

Источник — ``.service/ipset-service.txt`` репозитория Flowseal/zapret-discord-youtube
(тот же файл, что скачивает пункт «Update IPSet List» в ``service.bat``).
Обновление сохраняет текущий режим IPSet:

* ``loaded`` — полный список в ``ipset-all.txt``; свежий список пишется туда же
  и дублируется в ``ipset-all.txt.backup``;
* ``none`` — в ``ipset-all.txt`` остаётся заглушка ``203.0.113.113/32``, свежий
  список кладётся в ``ipset-all.txt.backup`` (включение IPSet подхватит его);
* ``any`` — ``ipset-all.txt`` остаётся пустым, свежий список — в ``.backup``.

Перед изменением файлов делается резервная копия в
``%LOCALAPPDATA%\\ZapretManager\\backup\\ipset-all-*.bak`` (хранятся последние 10).
"""

from __future__ import annotations

import ipaddress
import time
from pathlib import Path
from typing import Callable

from . import flowseal_fetch, paths, service_lists

PAGE_URL = (
    "https://github.com/Flowseal/zapret-discord-youtube/blob/main/"
    ".service/ipset-service.txt"
)
RAW_URL = (
    "https://raw.githubusercontent.com/Flowseal/zapret-discord-youtube/"
    "refs/heads/main/.service/ipset-service.txt"
)
SOURCE_URLS: tuple[str, ...] = (
    RAW_URL,
    "https://raw.githubusercontent.com/Flowseal/zapret-discord-youtube/"
    "main/.service/ipset-service.txt",
    "https://cdn.jsdelivr.net/gh/Flowseal/zapret-discord-youtube@main/"
    ".service/ipset-service.txt",
    "https://api.github.com/repos/Flowseal/zapret-discord-youtube/contents/"
    ".service/ipset-service.txt?ref=main",
)
MAX_BYTES = 8 * 1024 * 1024
MIN_ENTRIES = 1000
MAX_ENTRIES = 500_000
KEEP_BACKUPS = 10

Log = Callable[[str, str], None] | None


class IpSetError(RuntimeError):
    """Ошибка загрузки или проверки списка IPSet."""


def parse_list(text: str) -> list[str]:
    """Проверяет CIDR-список и возвращает канонические подсети."""
    if not isinstance(text, str) or not text.strip():
        raise IpSetError("пустой ответ")
    head = text[:512].lstrip().lower()
    if head.startswith("<!doctype") or head.startswith("<html"):
        raise IpSetError("вместо списка IPSet получена HTML-страница")
    entries: list[str] = []
    seen: set[str] = set()
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip().lstrip("\ufeff")
        if not line or line.startswith("#"):
            continue
        if len(line.split()) != 1:
            raise IpSetError(f"строка {number}: ожидалась одна подсеть CIDR")
        try:
            network = ipaddress.ip_network(line, strict=False)
        except ValueError as exc:
            raise IpSetError(f"строка {number}: некорректная подсеть «{line}»") from exc
        value = str(network)
        if value == service_lists.IPSET_PLACEHOLDER:
            continue
        if value not in seen:
            seen.add(value)
            entries.append(value)
        if len(entries) > MAX_ENTRIES:
            raise IpSetError("слишком много подсетей в списке IPSet")
    if len(entries) < MIN_ENTRIES:
        raise IpSetError(
            f"в списке IPSet слишком мало подсетей ({len(entries)} < {MIN_ENTRIES})"
        )
    return entries


def render(entries: list[str]) -> bytes:
    return ("\n".join(entries) + "\n").encode("utf-8")


def fetch_list(
    timeout: float = 15.0, log: Log = None
) -> tuple[list[str], str]:
    """Скачивает и проверяет .service/ipset-service.txt с GitHub (или WARP)."""
    text, source = flowseal_fetch.fetch_text(
        SOURCE_URLS,
        timeout=timeout,
        max_bytes=MAX_BYTES,
        log=log,
        label="IPSet",
    )
    return parse_list(text), source


def _read_lines(path: Path) -> list[str]:
    try:
        raw = path.read_bytes()
    except OSError:
        return []
    text = raw.decode("utf-8-sig", errors="replace")
    return [line.strip() for line in text.splitlines() if line.strip()]


def _backup_file(source: Path, log: Log = None) -> Path | None:
    if not source.is_file():
        return None
    try:
        backup_dir = paths.data_dir() / "backup"
        backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        target = backup_dir / f"ipset-all-{stamp}.bak"
        counter = 1
        while target.exists():
            target = backup_dir / f"ipset-all-{stamp}-{counter}.bak"
            counter += 1
        target.write_bytes(source.read_bytes())
        for stale in sorted(backup_dir.glob("ipset-all-*.bak"))[:-KEEP_BACKUPS]:
            try:
                stale.unlink()
            except OSError:
                pass
        return target
    except OSError as exc:
        if log:
            log("WARN", f"IPSet: не удалось сохранить резервную копию ({exc})")
        return None


def apply_list(
    root: Path,
    entries: list[str],
    log: Log = None,
    backup: bool = True,
) -> dict[str, object]:
    """Записывает свежий список, сохраняя текущий режим IPSet."""
    if not entries:
        raise IpSetError("пустой список подсетей")
    lists_dir = root / "lists"
    active = lists_dir / "ipset-all.txt"
    backup_file = lists_dir / "ipset-all.txt.backup"
    data = render(entries)
    mode = service_lists.ipset_state(root)
    active_changed = False
    backup_changed = False

    if mode == "loaded":
        current = _read_lines(active)
        active_changed = current != entries
        if active_changed:
            if backup:
                _backup_file(active, log)
            lists_dir.mkdir(parents=True, exist_ok=True)
            active.write_bytes(data)
        # Резервная копия для переключения режимов должна быть свежей.
        if _read_lines(backup_file) != entries:
            if backup and backup_file.is_file():
                _backup_file(backup_file, log)
            lists_dir.mkdir(parents=True, exist_ok=True)
            backup_file.write_bytes(data)
            backup_changed = True
    else:
        # none / any: активный файл-заглушку или пустой файл не трогаем.
        if _read_lines(backup_file) != entries:
            if backup and backup_file.is_file():
                _backup_file(backup_file, log)
            lists_dir.mkdir(parents=True, exist_ok=True)
            backup_file.write_bytes(data)
            backup_changed = True

    return {
        "mode": mode,
        "entries": len(entries),
        "changed": bool(active_changed or backup_changed),
        "active_changed": active_changed,
        "backup_changed": backup_changed,
    }


def sync(
    root: Path,
    timeout: float = 15.0,
    log: Log = None,
) -> dict[str, object]:
    """Скачивает свежий IPSet-список и обновляет файлы, сохраняя режим."""
    entries, source = fetch_list(timeout=timeout, log=log)
    result = apply_list(root, entries, log=log)
    result["source"] = source
    return result


def current_status(root: Path | None) -> dict[str, object]:
    """Текущее состояние IPSet-файлов (без сети): режим и число подсетей."""
    if root is None:
        return {"mode": "unknown", "entries": 0, "backup_entries": 0}
    mode = service_lists.ipset_state(root)
    lists_dir = root / "lists"
    active_lines = _read_lines(lists_dir / "ipset-all.txt")
    if mode == "loaded":
        entries = len(active_lines)
    else:
        entries = 0
    backup_entries = len(_read_lines(lists_dir / "ipset-all.txt.backup"))
    return {"mode": mode, "entries": entries, "backup_entries": backup_entries}
