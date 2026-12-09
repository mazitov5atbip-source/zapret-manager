"""Подготовка списков zapret под дополнительные сервисы.

Отвечает за две вещи:
1. Домены Telegram / WhatsApp / Instagram в ``lists/list-general-user.txt`` —
   чтобы правила `--hostlist` применяли обход к этому трафику.
2. Режим IPSet: ``lists/ipset-all.txt`` (полный список IP) вместо заглушки
   ``203.0.113.113/32`` — нужен для сервисов, которые соединяются по IP,
   а не по доменному имени (Telegram Desktop, частично Instagram/WhatsApp).
"""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlsplit

SERVICE_MARKER = "# zapret-manager: Telegram, WhatsApp, Instagram"
EXCLUDE_MARKER = "# zapret-manager: служебные домены Microsoft/Minecraft"
RUTRACKER_START = "# zapret-manager: rutracker (start)"
RUTRACKER_END = "# zapret-manager: rutracker (end)"
RUTRACKER_DOMAINS: tuple[str, ...] = (
    "rutracker.net",
    "rutracker.org",
)
SITES_START = "# zapret-manager: custom sites (start)"
SITES_END = "# zapret-manager: custom sites (end)"
EXCLUDED_START = "# zapret-manager: excluded sites (start)"
EXCLUDED_END = "# zapret-manager: excluded sites (end)"
IPSET_PLACEHOLDER = "203.0.113.113/32"

# Домены авторизации Microsoft/Minecraft: их нельзя трогать DPI-обходом,
# иначе вход в Minecraft обрывается (RemoteHostClosedError).
SAFE_EXCLUDE_DOMAINS: tuple[str, ...] = (
    "minecraftservices.com",
    "mojang.com",
    "minecraft-services.net",
)

# Домены, которые имеет смысл гнать через hostlist-правила стратегий.
SERVICE_DOMAINS: tuple[str, ...] = (
    "telegram.org",
    "telegram.me",
    "t.me",
    "tdesktop.com",
    "web.telegram.org",
    "api.telegram.org",
    "whatsapp.com",
    "whatsapp.net",
    "web.whatsapp.com",
    "static.whatsapp.net",
    "mmg.whatsapp.net",
    "wa.me",
    "instagram.com",
    "www.instagram.com",
    "i.instagram.com",
    "cdninstagram.com",
    "scontent.cdninstagram.com",
    "instagramstatic-a.akamaihd.net",
)


def ensure_service_domains(root: Path, domains: tuple[str, ...] = SERVICE_DOMAINS) -> str | None:
    """Один раз добавляет домены сервисов в list-general-user.txt.

    Возвращает сообщение для лога или None, если менять нечего.
    """
    lists_dir = root / "lists"
    path = lists_dir / "list-general-user.txt"
    try:
        lists_dir.mkdir(parents=True, exist_ok=True)
        text = ""
        if path.is_file():
            text = path.read_text(encoding="utf-8-sig", errors="replace")
        existing = {line.strip().lower() for line in text.splitlines()}
        missing = [domain for domain in domains if domain.lower() not in existing]
        if not missing:
            return None
        block = ("\n" if text.strip() else "") + (
            "" if SERVICE_MARKER in text else SERVICE_MARKER + "\n"
        )
        block += "\n".join(missing) + "\n"
        with path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(block)
        return (
            f"В list-general-user.txt добавлено доменов Telegram/WhatsApp/Instagram: "
            f"{len(missing)}"
        )
    except OSError as exc:
        return f"Не удалось обновить list-general-user.txt: {exc}"


def ensure_exclude_domains(
    root: Path, domains: tuple[str, ...] = SAFE_EXCLUDE_DOMAINS
) -> str | None:
    """Добавляет домены авторизации в list-exclude-user.txt.

    DPI-обход на этих доменах рвёт TLS, и Minecraft не может войти в аккаунт.
    Файл пользовательский и сохраняется при обновлении zapret.
    """
    lists_dir = root / "lists"
    path = lists_dir / "list-exclude-user.txt"
    try:
        lists_dir.mkdir(parents=True, exist_ok=True)
        text = ""
        if path.is_file():
            text = path.read_text(encoding="utf-8-sig", errors="replace")
        existing = {line.strip().lower() for line in text.splitlines()}
        missing = [domain for domain in domains if domain.lower() not in existing]
        if not missing:
            return None
        block = ("\n" if text.strip() else "") + (
            "" if EXCLUDE_MARKER in text else EXCLUDE_MARKER + "\n"
        )
        block += "\n".join(missing) + "\n"
        with path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(block)
        return (
            "В list-exclude-user.txt добавлены домены авторизации "
            f"Microsoft/Minecraft: {len(missing)}"
        )
    except OSError as exc:
        return f"Не удалось обновить list-exclude-user.txt: {exc}"


def set_rutracker(root: Path, enabled: bool) -> str | None:
    """Добавляет/убирает домены rutracker в list-general-user.txt."""
    path = root / "lists" / "list-general-user.txt"
    try:
        text = path.read_text(encoding="utf-8-sig", errors="replace") if path.is_file() else ""
        lines = text.splitlines()
        has_block = RUTRACKER_START in lines and RUTRACKER_END in lines
        if enabled and has_block:
            return None
        if not enabled and not has_block:
            return None

        cleaned: list[str] = []
        in_block = False
        for line in lines:
            stripped = line.strip()
            if stripped == RUTRACKER_START:
                in_block = True
                continue
            if stripped == RUTRACKER_END:
                in_block = False
                continue
            if not in_block:
                cleaned.append(line)

        if enabled:
            while cleaned and not cleaned[-1].strip():
                cleaned.pop()
            cleaned.append(RUTRACKER_START)
            cleaned.extend(RUTRACKER_DOMAINS)
            cleaned.append(RUTRACKER_END)

        path.parent.mkdir(parents=True, exist_ok=True)
        new_text = "\n".join(cleaned).rstrip() + "\n"
        path.write_text(new_text, encoding="utf-8", newline="\n")
        if enabled:
            return "Rutracker: домены добавлены в list-general-user.txt"
        return "Rutracker: домены убраны из list-general-user.txt"
    except OSError as exc:
        return f"Rutracker: не удалось обновить list-general-user.txt: {exc}"


def normalize_site(value: str) -> str | None:
    """Приводит ссылку/домен к виду для hostlist: example.com."""
    text = str(value or "").strip()
    if not text:
        return None
    if "://" not in text:
        text = "http://" + text
    try:
        parts = urlsplit(text)
    except ValueError:
        return None
    host = (parts.hostname or "").strip().lower().rstrip(".")
    if not host:
        return None
    if host.startswith("www."):
        host = host[4:]
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError:
        return None
    if re.fullmatch(r"\d+\.\d+\.\d+\.\d+", host):
        return None
    labels = host.split(".")
    if len(labels) < 2:
        return None
    for label in labels:
        if not re.fullmatch(r"[a-z0-9-]{1,63}", label):
            return None
        if label.startswith("-") or label.endswith("-"):
            return None
    return host


def set_custom_sites(root: Path, sites: list[str] | tuple[str, ...]) -> str | None:
    """Пишет пользовательские сайты в list-general-user.txt для обхода."""
    path = root / "lists" / "list-general-user.txt"
    normalized: list[str] = []
    seen: set[str] = set()
    for item in sites:
        domain = normalize_site(item)
        if domain and domain not in seen:
            seen.add(domain)
            normalized.append(domain)
    try:
        text = path.read_text(encoding="utf-8-sig", errors="replace") if path.is_file() else ""
        lines = text.splitlines()
        has_block = SITES_START in lines and SITES_END in lines
        if not normalized and not has_block:
            return None
        cleaned: list[str] = []
        in_block = False
        for line in lines:
            stripped = line.strip()
            if stripped == SITES_START:
                in_block = True
                continue
            if stripped == SITES_END:
                in_block = False
                continue
            if not in_block:
                cleaned.append(line)
        if normalized:
            while cleaned and not cleaned[-1].strip():
                cleaned.pop()
            cleaned.append(SITES_START)
            cleaned.extend(normalized)
            cleaned.append(SITES_END)
        path.parent.mkdir(parents=True, exist_ok=True)
        new_text = "\n".join(cleaned).rstrip() + "\n"
        if new_text == text:
            return None
        path.write_text(new_text, encoding="utf-8", newline="\n")
        if normalized:
            return (
                "Свои сайты для обхода: обновлён список в list-general-user.txt "
                f"({len(normalized)})"
            )
        return "Свои сайты для обхода: удалены из list-general-user.txt"
    except OSError as exc:
        return f"Свои сайты: не удалось обновить list-general-user.txt: {exc}"


def set_excluded_sites(
    root: Path, sites: list[str] | tuple[str, ...]
) -> str | None:
    """Пишет сайты, которые нужно исключить из обхода, в list-exclude-user.txt."""
    path = root / "lists" / "list-exclude-user.txt"
    normalized: list[str] = []
    seen: set[str] = set()
    for item in sites:
        domain = normalize_site(item)
        if domain and domain not in seen:
            seen.add(domain)
            normalized.append(domain)
    try:
        text = path.read_text(encoding="utf-8-sig", errors="replace") if path.is_file() else ""
        lines = text.splitlines()
        has_block = EXCLUDED_START in lines and EXCLUDED_END in lines
        if not normalized and not has_block:
            return None
        cleaned: list[str] = []
        in_block = False
        for line in lines:
            stripped = line.strip()
            if stripped == EXCLUDED_START:
                in_block = True
                continue
            if stripped == EXCLUDED_END:
                in_block = False
                continue
            if not in_block:
                cleaned.append(line)
        if normalized:
            while cleaned and not cleaned[-1].strip():
                cleaned.pop()
            cleaned.append(EXCLUDED_START)
            cleaned.extend(normalized)
            cleaned.append(EXCLUDED_END)
        path.parent.mkdir(parents=True, exist_ok=True)
        new_text = "\n".join(cleaned).rstrip() + "\n"
        if new_text == text:
            return None
        path.write_text(new_text, encoding="utf-8", newline="\n")
        if normalized:
            return (
                "Исключённые сайты: обновлён list-exclude-user.txt "
                f"({len(normalized)})"
            )
        return "Исключённые сайты: удалены из list-exclude-user.txt"
    except OSError as exc:
        return f"Исключённые сайты: не удалось обновить list-exclude-user.txt: {exc}"


def set_youtube_ws(root: Path, mode: str) -> str | None:
    """Пишет режим YouTube WS в utils/youtube_ws.enabled."""
    normalized = str(mode or "auto").strip().lower()
    allowed = {"auto", "disabled", "ws-fake", "ws-disorder", "ws-disorder2"}
    if normalized not in allowed:
        normalized = "auto"
    path = root / "utils" / "youtube_ws.enabled"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if normalized == "auto":
            # В service.bat отсутствие файла означает ws-disorder (режим по
            # умолчанию), поэтому «Авто (по zapret)» — это не «выключено».
            normalized = "ws-disorder"
        text = f"mode={normalized}\n"
        if path.is_file() and path.read_text(encoding="utf-8", errors="replace") == text:
            return None
        path.write_text(text, encoding="utf-8", newline="\n")
        return f"YouTube WS: режим {normalized}"
    except OSError as exc:
        return f"YouTube WS: ошибка записи: {exc}"


def ipset_state(root: Path) -> str:
    """'loaded' — полный список, 'none' — заглушка, 'any' — пустой файл."""
    path = root / "lists" / "ipset-all.txt"
    try:
        text = path.read_text(encoding="utf-8-sig", errors="replace").strip()
    except OSError:
        return "none"
    if not text:
        return "any"
    if IPSET_PLACEHOLDER in text and len(text) < 200:
        return "none"
    return "loaded"


def set_ipset_mode(root: Path, enabled: bool) -> str | None:
    """Включает/выключает IPSet-фильтр, сохраняя полный список в .backup."""
    lists_dir = root / "lists"
    path = lists_dir / "ipset-all.txt"
    backup = lists_dir / "ipset-all.txt.backup"
    try:
        lists_dir.mkdir(parents=True, exist_ok=True)
        state = ipset_state(root)

        if enabled:
            if state == "loaded":
                return None
            if not backup.is_file():
                return (
                    "IPSet: не найден ipset-all.txt.backup — обновите списки "
                    "в оригинальном zapret (пункт «Update IPSet List»)"
                )
            data = backup.read_bytes()
            if len(data) < 100:
                return "IPSet: резервный список пуст, включение пропущено"
            path.write_bytes(data)
            return "IPSet-фильтр включён: обход применяется к IP-адресам Telegram/Instagram/WhatsApp"

        if state == "none":
            return None
        # Выключаем: полный список сохраняем в .backup, чтобы не потерять.
        if not backup.is_file() and path.is_file() and path.stat().st_size > 200:
            path.replace(backup)
        path.write_text(IPSET_PLACEHOLDER + "\n", encoding="utf-8", newline="\n")
        return "IPSet-фильтр выключен"
    except OSError as exc:
        return f"IPSet: ошибка записи в lists: {exc}"
