"""Конфигурация приложения (config.json) с атомарным сохранением."""

from __future__ import annotations

import json
import os
import tempfile
import threading
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime
from pathlib import Path
from typing import Any

from . import dpapi


@dataclass
class Settings:
    quick_search: bool = True
    watchdog_enabled: bool = True
    check_interval: int = 20
    fail_threshold: int = 2
    request_timeout: float = 4.0
    bench_wait: float = 2.5
    min_success_rate: float = 0.7
    start_minimized: bool = True
    autostart: bool = False
    # Дополнительные сервисы: проверка и обход Telegram / WhatsApp / Instagram.
    extra_services: bool = True
    ipset_mode: bool = True
    # Блокировать QUIC (UDP 443) в браузерах, чтобы YouTube шёл по TCP.
    force_tcp: bool = False
    # Устанавливать обновления zapret с GitHub без подтверждения.
    auto_update: bool = False
    # Автоматически обновлять hosts (блок Telegram/Discord из .service/hosts Flowseal).
    hosts_auto_update: bool = True
    # Автоматически обновлять IPSet-список (lists/ipset-all.txt) из Flowseal.
    ipset_auto_update: bool = True
    # Игровой сервер для проверки доступности: host:port (например, Minecraft).
    minecraft_server: str = ""
    # Добавлять домены rutracker в список обхода zapret.
    rutracker: bool = False
    # Свои сайты/серверы для списка обхода zapret (нормализованные домены).
    custom_sites: list[str] = field(default_factory=list)
    # Сайты, которые нужно исключить из обхода zapret.
    excluded_sites: list[str] = field(default_factory=list)
    # Сайты из «Моих адресов», для которых отключён мониторинг доступности.
    no_probe_sites: list[str] = field(default_factory=list)
    # Логи: уровень записи, срок хранения, размеры.
    log_level: str = "INFO"
    log_keep_days: int = 14
    log_max_mb: int = 10
    log_total_mb: int = 200
    log_archive: bool = False
    # Автоматически откатывать zapret, если после обновления нет рабочих стратегий.
    auto_rollback: bool = True
    # Режим YouTube WS: auto/disabled/ws-fake/ws-disorder/ws-disorder2.
    youtube_ws: str = "auto"
    # Проксировать только YouTube-домены через Cloudflare WARP (встроенный usque).
    youtube_proxy_enabled: bool = False
    youtube_proxy_notice_accepted: bool = False
    # Уведомления: только ошибки / не беспокоить в полноэкранном режиме.
    notify_errors_only: bool = False
    notify_fullscreen: bool = True
    # Тема: light/dark/system.
    theme: str = "light"

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "Settings":
        if not isinstance(data, dict):
            return cls()
        allowed = {f.name for f in fields(cls)}
        values: dict[str, Any] = {}
        for key, value in data.items():
            if key not in allowed:
                continue
            try:
                if isinstance(getattr(cls(), key), bool):
                    values[key] = bool(value)
                elif isinstance(getattr(cls(), key), int):
                    values[key] = int(value)
                elif isinstance(getattr(cls(), key), float):
                    values[key] = float(value)
                else:
                    values[key] = value
            except (TypeError, ValueError):
                continue
        settings = cls(**values)
        settings.clamp()
        return settings

    def clamp(self) -> None:
        self.check_interval = max(10, min(120, int(self.check_interval)))
        self.fail_threshold = max(1, min(5, int(self.fail_threshold)))
        self.request_timeout = max(2.0, min(10.0, float(self.request_timeout)))
        self.bench_wait = max(1.0, min(10.0, float(self.bench_wait)))
        self.min_success_rate = max(0.0, min(1.0, float(self.min_success_rate)))
        sites: list[str] = []
        seen: set[str] = set()
        for item in self.custom_sites if isinstance(self.custom_sites, list) else []:
            text = str(item).strip().lower()
            if text and text not in seen:
                seen.add(text)
                sites.append(text)
        self.custom_sites = sites
        excluded: list[str] = []
        excluded_seen: set[str] = set()
        for item in self.excluded_sites if isinstance(self.excluded_sites, list) else []:
            text = str(item).strip().lower()
            if text and text not in excluded_seen and text not in seen:
                excluded_seen.add(text)
                excluded.append(text)
        self.excluded_sites = excluded
        no_probe: list[str] = []
        no_probe_seen: set[str] = set()
        for item in self.no_probe_sites if isinstance(self.no_probe_sites, list) else []:
            text = str(item).strip().lower().rstrip(".")
            if text and text not in no_probe_seen:
                no_probe_seen.add(text)
                no_probe.append(text)
        self.no_probe_sites = no_probe
        level = str(self.log_level or "INFO").upper()
        self.log_level = level if level in ("DEBUG", "INFO", "WARN", "ERROR") else "INFO"
        self.log_keep_days = max(1, min(365, int(self.log_keep_days)))
        self.log_max_mb = max(1, min(100, int(self.log_max_mb)))
        self.log_total_mb = max(50, min(2000, int(self.log_total_mb)))
        ws = str(self.youtube_ws or "auto").lower()
        if ws not in ("auto", "disabled", "ws-fake", "ws-disorder", "ws-disorder2"):
            ws = "auto"
        self.youtube_ws = ws
        theme = str(self.theme or "light").lower()
        if theme not in ("light", "dark", "system"):
            theme = "light"
        self.theme = theme

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class Config:
    """Потокобезопасная обёртка над config.json."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()
        self.data: dict[str, Any] = {
            "version": 1,
            "zapret_root": "",
            "zapret_version": "",
            "last_strategy": "",
            "last_update_check": "",
            "last_hosts_update": "",
            "last_ipset_update": "",
            "telegram_proxy": "",
            "settings": Settings().to_dict(),
            "ratings": {},
        }
        self.load()

    # ------------------------------------------------------------------ load
    def load(self) -> None:
        migrated_proxy = False
        with self._lock:
            if not self.path.is_file():
                return
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError, UnicodeDecodeError):
                return
            if not isinstance(raw, dict):
                return
            self.data["zapret_root"] = str(raw.get("zapret_root") or "")
            self.data["zapret_version"] = str(raw.get("zapret_version") or "")
            self.data["last_strategy"] = str(raw.get("last_strategy") or "")
            self.data["last_update_check"] = str(raw.get("last_update_check") or "")
            self.data["last_hosts_update"] = str(raw.get("last_hosts_update") or "")
            self.data["last_ipset_update"] = str(raw.get("last_ipset_update") or "")
            stored_proxy = str(raw.get("telegram_proxy") or "")
            if stored_proxy and not stored_proxy.startswith(dpapi.PREFIX):
                try:
                    stored_proxy = dpapi.protect(stored_proxy)
                    migrated_proxy = True
                except OSError:
                    pass
            self.data["telegram_proxy"] = stored_proxy
            ratings = raw.get("ratings")
            self.data["ratings"] = ratings if isinstance(ratings, dict) else {}
            self.data["settings"] = Settings.from_dict(raw.get("settings")).to_dict()
        if migrated_proxy:
            self.save()

    # ------------------------------------------------------------------ save
    def save(self) -> None:
        with self._lock:
            payload = json.dumps(self.data, ensure_ascii=False, indent=2)
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                fd, tmp_name = tempfile.mkstemp(
                    prefix=".config-", suffix=".json", dir=str(self.path.parent)
                )
                try:
                    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                        fh.write(payload)
                        fh.flush()
                        os.fsync(fh.fileno())
                    os.replace(tmp_name, self.path)
                finally:
                    if os.path.exists(tmp_name):
                        os.unlink(tmp_name)
            except OSError:
                # Не роняем приложение из-за прав на папку.
                try:
                    self.path.write_text(payload, encoding="utf-8")
                except OSError:
                    pass

    # -------------------------------------------------------------- settings
    @property
    def settings(self) -> Settings:
        with self._lock:
            return Settings.from_dict(self.data.get("settings"))

    def update_settings(self, **changes: Any) -> Settings:
        with self._lock:
            current = Settings.from_dict(self.data.get("settings")).to_dict()
            current.update(changes)
            settings = Settings.from_dict(current)
            self.data["settings"] = settings.to_dict()
            self.save()
            return settings

    # ------------------------------------------------------------------ misc
    @property
    def zapret_root(self) -> str:
        with self._lock:
            return str(self.data.get("zapret_root") or "")

    @zapret_root.setter
    def zapret_root(self, value: str) -> None:
        with self._lock:
            self.data["zapret_root"] = str(value or "")
            self.save()

    @property
    def last_strategy(self) -> str:
        with self._lock:
            return str(self.data.get("last_strategy") or "")

    @last_strategy.setter
    def last_strategy(self, value: str) -> None:
        with self._lock:
            self.data["last_strategy"] = str(value or "")
            self.save()

    @property
    def zapret_version(self) -> str:
        with self._lock:
            return str(self.data.get("zapret_version") or "")

    @zapret_version.setter
    def zapret_version(self, value: str) -> None:
        with self._lock:
            self.data["zapret_version"] = str(value or "")
            self.save()

    @property
    def last_update_check(self) -> str:
        with self._lock:
            return str(self.data.get("last_update_check") or "")

    @last_update_check.setter
    def last_update_check(self, value: str) -> None:
        with self._lock:
            self.data["last_update_check"] = str(value or "")
            self.save()

    @property
    def last_hosts_update(self) -> str:
        with self._lock:
            return str(self.data.get("last_hosts_update") or "")

    @last_hosts_update.setter
    def last_hosts_update(self, value: str) -> None:
        with self._lock:
            self.data["last_hosts_update"] = str(value or "")
            self.save()

    @property
    def last_ipset_update(self) -> str:
        with self._lock:
            return str(self.data.get("last_ipset_update") or "")

    @last_ipset_update.setter
    def last_ipset_update(self, value: str) -> None:
        with self._lock:
            self.data["last_ipset_update"] = str(value or "")
            self.save()

    @property
    def telegram_proxy(self) -> str:
        with self._lock:
            stored = str(self.data.get("telegram_proxy") or "")
        if not stored:
            return ""
        try:
            return dpapi.unprotect(stored)
        except Exception:  # noqa: BLE001
            return ""

    @telegram_proxy.setter
    def telegram_proxy(self, value: str) -> None:
        text = str(value or "").strip()
        if not text:
            stored = ""
        else:
            try:
                stored = dpapi.protect(text)
            except OSError:
                stored = text
        with self._lock:
            self.data["telegram_proxy"] = stored
            self.save()

    @property
    def ratings(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            ratings = self.data.get("ratings")
            if not isinstance(ratings, dict):
                ratings = {}
                self.data["ratings"] = ratings
            return ratings

    def set_rating(self, key: str, entry: dict[str, Any]) -> None:
        with self._lock:
            ratings = self.data.setdefault("ratings", {})
            entry = dict(entry)
            entry["tested_at"] = datetime.now().isoformat(timespec="seconds")
            ratings[key] = entry
            self.save()

    def mark_failure(self, key: str, error: str = "") -> None:
        with self._lock:
            ratings = self.data.setdefault("ratings", {})
            previous = ratings.get(key) if isinstance(ratings.get(key), dict) else {}
            previous.update(
                {
                    "ok": False,
                    "error": error or previous.get("error", ""),
                    "tested_at": datetime.now().isoformat(timespec="seconds"),
                }
            )
            ratings[key] = previous
            self.save()

    def working_ranked(self) -> list[tuple[str, dict[str, Any]]]:
        """Стратегии с успешной последней проверкой, по убыванию оценки."""
        with self._lock:
            ratings = dict(self.data.get("ratings") or {})
        ranked = [
            (key, value)
            for key, value in ratings.items()
            if isinstance(value, dict) and value.get("ok")
        ]
        ranked.sort(key=lambda item: float(item[1].get("score") or 0), reverse=True)
        return ranked
