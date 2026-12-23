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

# Основные сервисы, которые нельзя исключать из обхода: иначе YouTube/Discord
# перестают открываться при любых стратегиях.
CORE_SERVICE_DOMAINS: tuple[str, ...] = (
    "youtube.com",
    "youtu.be",
    "googlevideo.com",
    "ytimg.com",
    "youtubei.googleapis.com",
    "youtube-nocookie.com",
    "youtubekids.com",
    "discord.com",
    "discord.gg",
    "discordapp.com",
    "discordapp.net",
    "discord.media",
    "discordcdn.com",
    "discordstatus.com",
)

# Обязательные домены в основных списках стратегий (list-google.txt / list-general.txt).
REQUIRED_GOOGLE_DOMAINS: tuple[str, ...] = (
    "youtube.com",
    "youtu.be",
    "googlevideo.com",
    "ytimg.com",
    "youtubei.googleapis.com",
    "youtube-nocookie.com",
    "youtubekids.com",
    "youtube.googleapis.com",
    "youtubeembeddedplayer.googleapis.com",
    "youtube-ui.l.google.com",
    "wide-youtube.l.google.com",
    "yt-video-upload.l.google.com",
    "ytimg.l.google.com",
    "yt3.ggpht.com",
    "yt4.ggpht.com",
    "jnn-pa.googleapis.com",
)
REQUIRED_GENERAL_DOMAINS: tuple[str, ...] = (
    "discord.com",
    "discord.gg",
    "discordapp.com",
    "discordapp.net",
    "discord.media",
    "discordcdn.com",
    "discordattachments.com",
    "discordstatus.com",
)


def is_core_service_domain(domain: str) -> bool:
    """True, если домен относится к YouTube/Discord (его нельзя исключать)."""
    value = str(domain or "").strip().lower().lstrip("^!").rstrip(".")
    if not value:
        return False
    for core in CORE_SERVICE_DOMAINS:
        if value == core or value.endswith("." + core):
            return True
    return False


def filter_excluded_sites(
    sites: list[str] | tuple[str, ...],
) -> tuple[list[str], list[str]]:
    """Делит список исключений на (допустимые, запрещённые основные сервисы)."""
    allowed: list[str] = []
    blocked: list[str] = []
    for item in sites:
        domain = normalize_site(item) or str(item or "").strip().lower()
        if not domain:
            continue
        if is_core_service_domain(domain):
            blocked.append(domain)
        elif domain not in allowed:
            allowed.append(domain)
    return allowed, blocked


def _append_missing_domains(
    path: Path, domains: tuple[str, ...]
) -> tuple[int, list[str]]:
    """Дописывает отсутствующие домены в hostlist-файл. Возвращает (добавлено, список)."""
    try:
        text = path.read_text(encoding="utf-8-sig", errors="replace") if path.is_file() else ""
    except OSError:
        text = ""
    existing = {line.strip().lower() for line in text.splitlines()}
    missing = [domain for domain in domains if domain.lower() not in existing]
    if not missing:
        return 0, []
    path.parent.mkdir(parents=True, exist_ok=True)
    prefix = "" if not text.strip() or text.endswith("\n") else "\n"
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(prefix + "\n".join(missing) + "\n")
    return len(missing), missing


def ensure_required_domains(root: Path) -> list[str]:
    """Проверяет, что в list-google.txt и list-general.txt есть YouTube и Discord."""
    lists_dir = root / "lists"
    messages: list[str] = []
    for filename, domains, label in (
        ("list-google.txt", REQUIRED_GOOGLE_DOMAINS, "YouTube"),
        ("list-general.txt", REQUIRED_GENERAL_DOMAINS, "Discord"),
    ):
        count, missing = _append_missing_domains(lists_dir / filename, domains)
        if count:
            messages.append(
                f"Список {filename}: добавлено {count} обязательных доменов {label} "
                f"({', '.join(missing[:4])}{'…' if len(missing) > 4 else ''})"
            )
    return messages


def strip_core_exclusions(root: Path) -> str | None:
    """Убирает YouTube/Discord из list-exclude-user.txt, если они там оказались."""
    path = root / "lists" / "list-exclude-user.txt"
    if not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return None
    kept: list[str] = []
    removed: list[str] = []
    for line in text.splitlines():
        value = line.strip().lower().lstrip("^!")
        if value and not value.startswith("#") and is_core_service_domain(value):
            removed.append(value)
            continue
        kept.append(line)
    if not removed:
        return None
    try:
        path.write_text("\n".join(kept).rstrip() + "\n", encoding="utf-8", newline="\n")
    except OSError as exc:
        return f"Не удалось убрать основные сервисы из list-exclude-user.txt: {exc}"
    return (
        "Из list-exclude-user.txt убраны основные сервисы (нельзя исключать из обхода): "
        + ", ".join(dict.fromkeys(removed))
    )


def build_warnings(root: Path) -> list[str]:
    """Предупреждения о проблемах сборки zapret (заглушка ipset, нет winws)."""
    warnings: list[str] = []
    backup = root / "lists" / "ipset-all.txt.backup"
    if ipset_state(root) == "none" and not backup.is_file():
        warnings.append(
            "IPSet-список — заглушка, а ipset-all.txt.backup не найден: "
            "IP-профили не работают. Обновите списки в оригинальном zapret."
        )
    if not (root / "bin" / "winws2.exe").is_file() and not (root / "bin" / "winws.exe").is_file():
        warnings.append("В папке zapret нет bin\\winws2.exe или bin\\winws.exe.")
    return warnings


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


def cleanup_general_user(root: Path) -> str | None:
    """Убирает дубли строк и шаблонный домен из list-general-user.txt."""
    path = root / "lists" / "list-general-user.txt"
    if not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return None
    lines = text.splitlines()
    real_domains = [
        line.strip().lower()
        for line in lines
        if line.strip()
        and not line.strip().startswith("#")
        and line.strip().lower() != "domain.example.abc"
    ]
    drop_placeholder = bool(real_domains)
    cleaned: list[str] = []
    seen: set[str] = set()
    removed_dups = 0
    removed_placeholder = 0
    for line in lines:
        stripped = line.strip()
        if not stripped:
            if cleaned and cleaned[-1] == "":
                continue
            cleaned.append("")
            continue
        if stripped.startswith("#"):
            key = "#" + stripped.lower()
            if key in seen:
                removed_dups += 1
                continue
            seen.add(key)
            cleaned.append(line.rstrip())
            continue
        low = stripped.lower()
        if drop_placeholder and low == "domain.example.abc":
            removed_placeholder += 1
            continue
        if low in seen:
            removed_dups += 1
            continue
        seen.add(low)
        cleaned.append(stripped)
    new_text = "\n".join(cleaned).strip("\n") + "\n"
    if new_text == text or new_text == text.replace("\r\n", "\n"):
        return None
    try:
        path.write_text(new_text, encoding="utf-8", newline="\n")
    except OSError as exc:
        return f"list-general-user.txt: не удалось очистить: {exc}"
    parts: list[str] = []
    if removed_dups:
        parts.append(f"дублей строк: {removed_dups}")
    if removed_placeholder:
        parts.append("убран шаблонный domain.example.abc")
    return "list-general-user.txt очищен (" + ", ".join(parts) + ")"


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
    blocked: list[str] = []
    seen: set[str] = set()
    for item in sites:
        domain = normalize_site(item)
        if not domain or domain in seen:
            continue
        if is_core_service_domain(domain):
            blocked.append(domain)
            continue
        seen.add(domain)
        normalized.append(domain)
    try:
        text = path.read_text(encoding="utf-8-sig", errors="replace") if path.is_file() else ""
        lines = text.splitlines()
        has_block = EXCLUDED_START in lines and EXCLUDED_END in lines
        if not normalized and not has_block:
            if blocked:
                return "Нельзя исключать из обхода: " + ", ".join(blocked)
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
        # На случай, если основные сервисы попали в файл в обход блока приложения.
        cleaned = [
            line
            for line in cleaned
            if not (
                line.strip()
                and not line.strip().startswith("#")
                and is_core_service_domain(line.strip())
            )
        ]
        if normalized:
            while cleaned and not cleaned[-1].strip():
                cleaned.pop()
            cleaned.append(EXCLUDED_START)
            cleaned.extend(normalized)
            cleaned.append(EXCLUDED_END)
        path.parent.mkdir(parents=True, exist_ok=True)
        new_text = "\n".join(cleaned).rstrip() + "\n"
        note = (
            "; нельзя исключать из обхода: " + ", ".join(blocked)
            if blocked
            else ""
        )
        if new_text == text:
            if blocked:
                return "Нельзя исключать из обхода: " + ", ".join(blocked)
            return None
        path.write_text(new_text, encoding="utf-8", newline="\n")
        if normalized:
            return (
                "Исключённые сайты: обновлён list-exclude-user.txt "
                f"({len(normalized)}){note}"
            )
        return "Исключённые сайты: удалены из list-exclude-user.txt" + note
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
