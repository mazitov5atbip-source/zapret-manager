"""Контроллер: единая очередь фоновых задач, бенчмарк и watchdog."""

from __future__ import annotations

import queue
import re
import shutil
import tempfile
import threading
import time
import traceback
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from PyQt6.QtCore import QObject, pyqtSignal

from . import activity, autostart, bcu, conflicts, diagnostics, discord, discord_diag, dns_check, flowseal_hosts, gearup, health, ipset_sync, netch, network, paths, probes, quic_block, selfupdate, service_lists, telegram, updater, youtube, youtube_proxy
from .applog import FileLogger, directory_size, prune_logs
from .config import Config, Settings
from .strategies import Strategy, scan_strategies
from .version import APP_VERSION
from .winws import WinwsError, WinwsManager

STATUS_ACTIVE = "active"
STATUS_TESTING = "testing"
STATUS_RECONNECTING = "reconnecting"
STATUS_NO_INTERNET = "no_internet"
STATUS_ERROR = "error"
STATUS_STOPPED = "stopped"
STATUS_STARTING = "starting"

# Каждый N-й цикл watchdog делает полную проверку (все цели, включая targets.txt),
# чтобы ловить не только полный отказ, но и частичную деградацию стратегии.
FULL_CHECK_EVERY = 5

STATUS_LABELS = {
    STATUS_ACTIVE: "Обход активен",
    STATUS_TESTING: "Тестирование стратегий",
    STATUS_RECONNECTING: "Переподключение",
    STATUS_NO_INTERNET: "Нет интернета",
    STATUS_ERROR: "Ошибка",
    STATUS_STOPPED: "Остановлено",
    STATUS_STARTING: "Запуск…",
}


@dataclass
class RatingRow:
    key: str
    name: str
    ok: bool
    success_rate: float | None
    avg_ms: int | None
    score: int | None
    tested_at: str
    error: str


class Controller(QObject):
    log_line = pyqtSignal(str, str)  # level, line
    status_changed = pyqtSignal(str, str)  # status, detail
    strategy_changed = pyqtSignal(str)  # имя текущей или ""
    strategies_changed = pyqtSignal(object)  # list[Strategy]
    ratings_changed = pyqtSignal(object)  # list[RatingRow]
    progress = pyqtSignal(int, int, str)  # сделано, всего, имя
    notify = pyqtSignal(str, str, str)  # level, title, message
    autostart_changed = pyqtSignal(bool)
    update_available = pyqtSignal(object)  # {"tag","local","page_url"} или None
    zapret_version_changed = pyqtSignal(str)
    telegram_status = pyqtSignal(str, str)  # level, message
    services_changed = pyqtSignal(object)  # {сервис: {"state","detail","components"}}
    diagnostics_updated = pyqtSignal(object)  # снимок реальных измерений для вкладки «Диагностика»
    manager_update_available = pyqtSignal(object)
    bcu_changed = pyqtSignal(bool)
    bcu_update_available = pyqtSignal(object)
    discord_changed = pyqtSignal(bool)
    gearup_changed = pyqtSignal(bool)
    netch_changed = pyqtSignal(bool)
    hosts_sync_finished = pyqtSignal(object)
    ipset_sync_finished = pyqtSignal(object)
    gearup_drivers_changed = pyqtSignal(object)
    youtube_proxy_changed = pyqtSignal(object)
    download_progress = pyqtSignal(object)
    custom_sites_changed = pyqtSignal(object)
    site_status_changed = pyqtSignal(object)
    game_server_status = pyqtSignal(object)
    quit_requested = pyqtSignal()

    def __init__(self, config: Config, root: Path | None) -> None:
        super().__init__()
        self.config = config
        self.root = root
        self.logger = FileLogger(
            paths.logs_dir(),
            keep_days=self.config.settings.log_keep_days,
            level=self.config.settings.log_level,
            max_bytes=self.config.settings.log_max_mb * 1024 * 1024,
        )
        self.winws = WinwsManager(root or paths.app_dir(), paths.logs_dir(), self._log)
        self.strategies: list[Strategy] = []
        self.status = STATUS_STOPPED
        self.status_detail = "Приложение запущено"
        self.current: Strategy | None = None

        self._jobs: queue.Queue[tuple[str | None, Callable[[], None] | None]] = queue.Queue()
        self._pending: set[str] = set()
        self._pending_lock = threading.Lock()
        self._stop = threading.Event()
        self._cancel = threading.Event()
        self._worker: threading.Thread | None = None
        self._watchdog: threading.Thread | None = None
        self._fail_streak = 0
        self._retry_at = 0.0
        self._last_watchdog_tick = 0.0
        self._watchdog_round = 0
        self._video_fail_streak = 0
        self._last_conflict_check = 0.0
        self._last_game_check = 0.0
        self._last_log_prune = 0.0
        self._last_site_check = 0.0
        self.site_status: dict[str, dict[str, Any]] = {}
        self._download_cancel = threading.Event()
        self.bcu_update_tag = ""
        self.youtube_proxy_status: dict[str, Any] = youtube_proxy.status()
        self._last_youtube_proxy_check = 0.0
        self._youtube_proxy_fail_streak = 0
        self._youtube_proxy_last_try = 0.0
        self._youtube_proxy_was_active = False
        self._last_benchmark_ok: bool | None = None
        self._game_server_ok: bool | None = None
        self._conflict_seen: set[str] = set()
        self._last_switch_at = 0.0
        self._shutdown_done = False
        self.latest_release: updater.ReleaseInfo | None = None
        self.manager_release: selfupdate.ManagerRelease | None = None
        self._update_thread: threading.Thread | None = None
        self._missing_notified: set[str] = set()
        self._site_last_fail: dict[str, str] = {}
        self._rust_yield_started = False
        self._last_gearup_driver_check = 0.0
        self._gearup_drivers_seen: tuple[str, ...] | None = None
        # Состояние компонентов сервисов и независимые счётчики сбоев.
        self._components: dict[str, dict[str, dict[str, Any]]] = {}
        self._service_fail_counts: dict[str, int] = {}
        self._service_retry_at: dict[str, float] = {}
        self._confirm_at = 0.0
        self._deferred_recovery = False
        self._recovery_in_progress = False
        self._switch_backoff = 0
        self._last_full_check = 0.0
        self._started_mono = time.monotonic()
        self._started_at = datetime.now().isoformat(timespec="seconds")
        self._reconnect_count = 0
        self._last_failure_reason = ""
        self._last_success_at = ""
        self._diag_latest: dict[str, Any] = {}
        self._last_dns_results: list[dict[str, Any]] = []
        self._resume_grace_until = 0.0
        self._last_mono_tick = time.monotonic()
        self._last_net_key: str | None = None
        self._last_net_check = 0.0
        self._last_report: probes.Report | None = None
        self._last_avg_ms: int | None = None
        self._update_in_progress = False
        self._activity_status: dict[str, Any] = {"protected": False, "reasons": [], "manual": False}

        if root is not None and not self.config.zapret_version:
            detected = updater.detect_local_version(root)
            if detected:
                self.config.zapret_version = detected

        # YouTube WS вшивается в аргументы стратегии при разборе .bat.
        # Применяем сохранённый режим ДО первого сканирования, иначе чужой
        # или оставшийся utils/youtube_ws.enabled попадёт в команду, а
        # приложение при этом покажет «режим отключён».
        if root is not None:
            service_lists.set_youtube_ws(root, self.config.settings.youtube_ws)

        self.rescan(announce=False)
        self._sync_autostart_state()

    # ------------------------------------------------------------------ utils
    def _log(self, level: str, message: str) -> None:
        line = self.logger.write(level, message)
        try:
            self.log_line.emit(level.upper(), line)
        except RuntimeError:
            pass

    def log_message(self, level: str, message: str) -> None:
        """Публичный лог для UI."""
        self._log(level, message)

    def _notify(self, level: str, title: str, message: str) -> None:
        settings = self.config.settings
        if settings.notify_errors_only and level not in ("warning", "error"):
            return
        if (
            settings.notify_fullscreen
            and level == "info"
            and conflicts.is_fullscreen()
        ):
            return
        try:
            self.notify.emit(level, title, message)
        except RuntimeError:
            pass

    def _set_status(self, status: str, detail: str = "") -> None:
        self.status = status
        self.status_detail = detail or STATUS_LABELS.get(status, status)
        self.status_changed.emit(self.status, self.status_detail)

    @property
    def current_name(self) -> str:
        return self.current.name if self.current else ""

    def _sync_autostart_state(self) -> None:
        try:
            actual = autostart.is_enabled()
            if actual != self.config.settings.autostart:
                self.config.update_settings(autostart=actual)
        except Exception:  # noqa: BLE001
            pass

    # --------------------------------------------------------------- lifecycle
    def start(self) -> None:
        self._stop.clear()
        self._worker = threading.Thread(target=self._worker_loop, name="zm-worker", daemon=True)
        self._worker.start()
        self._watchdog = threading.Thread(
            target=self._watchdog_loop, name="zm-watchdog", daemon=True
        )
        self._watchdog.start()
        self._update_thread = threading.Thread(
            target=self._update_loop, name="zm-updates", daemon=True
        )
        self._update_thread.start()

        if self.root is None:
            self._set_status(
                STATUS_ERROR,
                "Не найдена папка zapret с bin/winws.exe и general*.bat",
            )
            self._log("ERROR", "Не найдена папка zapret. Укажите её в настройках.")
            self._notify("error", "Zapret Manager", "Не найдена папка zapret")
            return

        self._log("INFO", "=" * 60)
        self._log(
            "INFO",
            f"Zapret Manager {APP_VERSION} · zapret {self.zapret_version or 'версия неизвестна'}",
        )
        self._log("INFO", f"Папка zapret: {self.root}")
        self._log("INFO", f"Стратегий найдено: {len(self.strategies)}")
        if not paths.is_admin():
            self._log("WARN", "Приложение запущено без прав администратора — winws.exe может не стартовать")

        if conflicts.rust_manager_pids():
            self._log(
                "WARN",
                "Обнаружен Zapret Manager RS — закрываю его и передаю управление Python-версии",
            )
            if conflicts.stop_rust_manager(self._log):
                self._notify(
                    "info",
                    "Zapret Manager",
                    "Zapret Manager RS закрыт — управление у Python-версии",
                )
            else:
                self._notify(
                    "warning",
                    "Zapret Manager",
                    "Не удалось закрыть Zapret Manager RS — два менеджера могут конфликтовать",
                )

        self._cancel.clear()
        if self.config.settings.hosts_auto_update and self._hosts_sync_due():
            self._submit(
                "hosts-sync", lambda: self._job_update_hosts(False), dedupe=True
            )
        if self.config.settings.ipset_auto_update and self._ipset_sync_due():
            self._submit(
                "ipset-sync", lambda: self._job_update_ipset(False), dedupe=True
            )
        self._submit("startup", self._job_startup)
        self._submit("dns", self._job_check_dns, dedupe=True)

    def shutdown(self) -> None:
        if self._shutdown_done:
            return
        self._shutdown_done = True
        self._log("INFO", "Завершение работы: останавливаю winws.exe")
        self._stop.set()
        self._cancel.set()
        self.winws.close()
        self._jobs.put((None, None))
        if self._worker and self._worker.is_alive():
            self._worker.join(timeout=6)
        try:
            # Повторная страховка: задача могла стартовать процесс в последний момент.
            self.winws.kill_all("выход из приложения")
            # Снимаем правила QUIC, чтобы они не остались после закрытия.
            quic_block.apply(False, None)
            # Снимаем PAC-политику YouTube WARP и возвращаем WARP в исходный режим.
            try:
                youtube_proxy.deactivate(None)
            except Exception:  # noqa: BLE001
                pass
        finally:
            self.logger.close()

    # ------------------------------------------------------------ job plumbing
    def _submit(self, name: str, job: Callable[[], None], dedupe: bool = True) -> None:
        with self._pending_lock:
            if dedupe and name in self._pending:
                return
            self._pending.add(name)
        self._jobs.put((name, job))

    def _worker_loop(self) -> None:
        while not self._stop.is_set():
            try:
                name, job = self._jobs.get(timeout=0.5)
            except queue.Empty:
                continue
            if job is None:
                break
            try:
                if not self._stop.is_set():
                    job()
            except Exception as exc:  # noqa: BLE001 — задача не должна убивать воркер
                self._log("ERROR", f"Ошибка фоновой задачи «{name}»: {exc}")
                self._log("DEBUG", traceback.format_exc())
            finally:
                with self._pending_lock:
                    if name:
                        self._pending.discard(name)

    def _sleep(self, seconds: float) -> bool:
        """Прерываемый сон. False — приложение завершается/задача отменена."""
        deadline = time.monotonic() + max(0.0, seconds)
        while True:
            if self._stop.is_set() or self._cancel.is_set():
                return False
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return True
            time.sleep(min(0.15, remaining))

    # ------------------------------------------------------------------ public
    def rescan(self, announce: bool = True) -> None:
        if self.root is None:
            self.strategies = []
            self.strategies_changed.emit([])
            self.ratings_changed.emit([])
            return
        strategies, warnings = scan_strategies(self.root)
        self.strategies = strategies
        for warning in warnings:
            self._log("WARN", warning)
        if announce:
            self._log("INFO", f"Список стратегий обновлён: {len(strategies)}")
        self.strategies_changed.emit(list(strategies))
        self.ratings_changed.emit(self.ratings_view())

    def set_root(self, path: str | Path) -> tuple[bool, str]:
        candidate = Path(path).expanduser()
        resolved = paths.resolve_root(candidate)
        if resolved is None:
            return False, "В выбранной папке нет bin\\winws.exe и general*.bat"
        if self.root and resolved == self.root:
            return True, "Папка уже используется"
        self._cancel.set()
        self.root = resolved
        self.winws.reset_service_check()
        self.current = None
        self.config.zapret_root = str(resolved)
        self.strategy_changed.emit("")
        service_lists.set_youtube_ws(resolved, self.config.settings.youtube_ws)
        self.rescan()
        self._log("INFO", f"Папка zapret изменена: {resolved}")
        self._submit("setroot", self._job_set_root, dedupe=False)
        return True, str(resolved)

    def _job_set_root(self) -> None:
        # winws.root обновляем только здесь: очередь задач гарантирует,
        # что прежний бенчмарк уже завершился и не запустит процесс с новыми путями.
        self.winws.root = self.root or self.winws.root
        detected = updater.detect_local_version(self.root)
        if detected:
            self.config.zapret_version = detected
            self.zapret_version_changed.emit(detected)
        self.winws.kill_all("смена папки zapret")
        self._cancel.clear()
        self._job_startup()

    def benchmark(self, quick: bool | None = None) -> None:
        use_quick = self.config.settings.quick_search if quick is None else quick
        self._cancel.clear()
        self._submit("benchmark", lambda: self._job_benchmark(use_quick, "вручную"))

    def cancel_benchmark(self) -> None:
        self._cancel.set()
        self._log("WARN", "Перебор отменён пользователем")

    def reconnect(self) -> None:
        self._cancel.clear()
        self._submit("switch", self._job_reconnect, dedupe=True)

    def switch_to(self, key: str) -> None:
        self._cancel.clear()
        self._submit("switch", lambda: self._job_switch(key), dedupe=True)

    def stop_bypass(self) -> None:
        self._cancel.set()
        self._submit("stop", self._job_stop, dedupe=False)

    def update_settings(self, **changes: Any) -> Settings:
        if "custom_sites" in changes and isinstance(changes["custom_sites"], (list, tuple)):
            blocked_gear = [
                str(item)
                for item in changes["custom_sites"]
                if gearup.is_gearup_domain(str(item))
            ]
            if blocked_gear:
                changes["custom_sites"] = [
                    item
                    for item in changes["custom_sites"]
                    if not gearup.is_gearup_domain(str(item))
                ]
                self._log(
                    "WARN",
                    "Домены GearUP нельзя добавлять в обход zapret — убраны: "
                    + ", ".join(blocked_gear),
                )
        settings = self.config.update_settings(**changes)
        self._log("INFO", "Настройки сохранены")
        if "excluded_sites" in changes:
            allowed, blocked = service_lists.filter_excluded_sites(
                self.config.settings.excluded_sites
            )
            if blocked:
                settings = self.config.update_settings(excluded_sites=allowed)
                self._log(
                    "WARN",
                    "Нельзя исключать из обхода: " + ", ".join(blocked),
                )
        if {"ipset_mode", "extra_services"} & set(changes):
            self._submit("lists", self._prepare_lists, dedupe=True)
        if "rutracker" in changes and self.root is not None:
            message = service_lists.set_rutracker(
                self.root, self.config.settings.rutracker
            )
            if message:
                self._log("INFO", message)
            self._cancel.clear()
            self._submit("switch", self._job_reconnect, dedupe=True)
        if "minecraft_server" in changes:
            self._submit("game-check", self._job_check_game_server, dedupe=True)
        if "youtube_ws" in changes and self.root is not None:
            message = service_lists.set_youtube_ws(
                self.root, self.config.settings.youtube_ws
            )
            if message:
                self._log("INFO", message)
            # Режим WS вшивается в аргументы стратегии при разборе .bat,
            # поэтому без повторного сканирования настройка не применится
            # до перезапуска приложения.
            self.rescan(announce=False)
            self._cancel.clear()
            self._submit("switch", self._job_reconnect, dedupe=True)
        if {"log_level", "log_max_mb", "log_keep_days"} & set(changes):
            current = self.config.settings
            self.logger.configure(
                level=current.log_level,
                max_bytes=current.log_max_mb * 1024 * 1024,
                keep_days=current.log_keep_days,
            )
        if {"log_keep_days", "log_total_mb", "log_archive"} & set(changes):
            self._prune_winws_logs()
        if "force_tcp" in changes:
            self._submit("force-tcp", self._apply_force_tcp, dedupe=True)
        if changes.get("hosts_auto_update") and self._hosts_sync_due():
            self._submit(
                "hosts-sync", lambda: self._job_update_hosts(False), dedupe=True
            )
        if changes.get("ipset_auto_update") and self._ipset_sync_due():
            self._submit(
                "ipset-sync", lambda: self._job_update_ipset(False), dedupe=True
            )
        return settings

    def add_custom_site(
        self, value: str, mode: str = "bypass"
    ) -> tuple[bool, str]:
        domain = service_lists.normalize_site(value)
        if not domain:
            return False, (
                "Не удалось распознать домен. Пример: https://example.com/path"
            )
        bypass = list(self.config.settings.custom_sites)
        excluded = list(self.config.settings.excluded_sites)
        if mode == "exclude":
            if service_lists.is_core_service_domain(domain):
                return False, (
                    f"Нельзя исключить {domain}: YouTube и Discord — основные "
                    "сервисы обхода."
                )
            if domain in excluded:
                return False, f"Домен уже исключён: {domain}"
            if domain in bypass:
                bypass.remove(domain)
            excluded.append(domain)
        else:
            if gearup.is_gearup_domain(domain):
                return False, (
                    f"Домен {domain} относится к GearUP Booster — он не добавляется "
                    "в обход zapret: GearUP работает через стабильные адреса в hosts, "
                    "а обход может ломать его TLS."
                )
            if domain in bypass:
                return False, f"Домен уже добавлен: {domain}"
            if domain in excluded:
                excluded.remove(domain)
            bypass.append(domain)
        self.config.update_settings(
            custom_sites=bypass, excluded_sites=excluded
        )
        if self.root is not None:
            message = service_lists.set_custom_sites(self.root, bypass)
            if message:
                self._log("INFO", message)
            message = service_lists.set_excluded_sites(self.root, excluded)
            if message:
                self._log("INFO", message)
            self._cancel.clear()
            self._submit("switch", self._job_reconnect, dedupe=True)
        self._log(
            "INFO",
            f"{'Исключён' if mode == 'exclude' else 'Добавлен'} сайт: {domain}",
        )
        self.custom_sites_changed.emit(bypass)
        return True, domain

    def remove_custom_site(
        self, domain: str, mode: str = "bypass"
    ) -> tuple[bool, str]:
        bypass = list(self.config.settings.custom_sites)
        excluded = list(self.config.settings.excluded_sites)
        target = excluded if mode == "exclude" else bypass
        if domain not in target:
            return False, f"Домен не найден: {domain}"
        target.remove(domain)
        no_probe = [
            site for site in self.config.settings.no_probe_sites if site != domain
        ]
        self.config.update_settings(
            custom_sites=bypass, excluded_sites=excluded, no_probe_sites=no_probe
        )
        self._site_last_fail.pop(domain, None)
        self.site_status.pop(domain, None)
        if self.root is not None:
            message = service_lists.set_custom_sites(self.root, bypass)
            if message:
                self._log("INFO", message)
            message = service_lists.set_excluded_sites(self.root, excluded)
            if message:
                self._log("INFO", message)
            self._cancel.clear()
            self._submit("switch", self._job_reconnect, dedupe=True)
        self._log("INFO", f"Удалён сайт: {domain}")
        self.custom_sites_changed.emit(bypass)
        self.site_status_changed.emit(dict(self.site_status))
        return True, domain

    def set_minecraft_server(self, value: str) -> tuple[bool, str]:
        text = str(value or "").strip()
        if text:
            if text.isdigit():
                return False, "Укажите домен или IP, а не только порт"
            if "://" in text:
                from urllib.parse import urlsplit

                parts = urlsplit(text)
                host = (parts.hostname or "").strip()
                port = parts.port or 25565
                if not host:
                    return False, "Неверный адрес. Пример: myserver.example.com:25565"
                text = f"{host}:{port}"
            parsed = probes.parse_server_address(text)
            if parsed is None:
                return False, "Неверный адрес. Пример: myserver.example.com:25565"
            host, port = parsed
            if not host or " " in host or not re.fullmatch(
                r"[A-Za-z0-9._:-]+", host
            ):
                return False, "Неверный адрес. Пример: myserver.example.com:25565"
            text = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
        self.update_settings(minecraft_server=text)
        return True, text

    def set_autostart(self, enabled: bool) -> tuple[bool, str]:
        ok, message = autostart.enable() if enabled else autostart.disable()
        if ok:
            self.config.update_settings(autostart=enabled)
            self._log("INFO", message)
            self.autostart_changed.emit(enabled)
        else:
            self._log("ERROR", f"Автозапуск: {message}")
            self.autostart_changed.emit(autostart.is_enabled())
        return ok, message

    # ---------------------------------------------------------------- updates
    @property
    def zapret_version(self) -> str:
        stored = self.config.zapret_version
        if stored:
            return stored
        detected = updater.detect_local_version(self.root)
        if detected:
            self.config.zapret_version = detected
        return detected

    def check_updates(self, manual: bool = True) -> None:
        self._submit(
            "update-check",
            lambda: self._job_check_updates(manual),
            dedupe=not manual,
        )

    def install_update(self) -> None:
        self._submit("update-install", self._job_install_update, dedupe=True)

    def check_manager_updates(self, manual: bool = True) -> None:
        self._submit(
            "manager-check",
            lambda: self._job_check_manager(manual),
            dedupe=not manual,
        )

    def install_manager_update(self) -> None:
        self._submit("manager-install", self._job_install_manager, dedupe=True)

    def install_bcu(self) -> None:
        self._submit("bcu-install", self._job_install_bcu, dedupe=True)

    def update_bcu(self) -> None:
        self._submit("bcu-update", self._job_install_bcu, dedupe=True)

    def install_discord(self) -> None:
        self._submit("discord-install", self._job_install_discord, dedupe=True)

    def install_gearup(self) -> None:
        self._submit("gearup-install", self._job_install_gearup, dedupe=True)

    def install_netch(self) -> None:
        self._submit("netch-install", self._job_install_netch, dedupe=True)

    def update_hosts(self, manual: bool = True) -> None:
        """Обновить hosts (блок Telegram/Discord из .service/hosts Flowseal)."""
        if manual:
            self._log("INFO", "Hosts Telegram/Discord: обновление по Flowseal .service/hosts…")
        self._submit(
            "hosts-sync", lambda: self._job_update_hosts(manual), dedupe=True
        )

    def update_ipset(self, manual: bool = True) -> None:
        """Обновить IPSet-список (lists/ipset-all.txt) из Flowseal."""
        if manual:
            self._log("INFO", "IPSet: обновление списка по Flowseal .service/ipset-service.txt…")
        self._submit(
            "ipset-sync", lambda: self._job_update_ipset(manual), dedupe=True
        )

    def cancel_download(self) -> None:
        self._download_cancel.set()
        self._log("WARN", "Скачивание отменено пользователем")

    def check_bcu_update(self) -> None:
        self._submit("bcu-check", self._job_check_bcu, dedupe=True)

    def _job_check_bcu(self) -> None:
        available, tag = bcu.update_available()
        self.bcu_update_tag = tag if available else ""
        self.bcu_update_available.emit(self.bcu_update_tag or None)
        if available and tag:
            self._log("INFO", f"BCU: доступно обновление {tag}")

    def remove_bcu(self) -> None:
        self._submit("bcu-remove", self._job_remove_bcu, dedupe=True)

    def _job_remove_bcu(self) -> None:
        removed = bcu.remove()
        if removed:
            self._log("INFO", "BCU: удалён — " + "; ".join(str(p) for p in removed))
            self._notify("info", "Zapret Manager", "Bulk Crap Uninstaller удалён")
        else:
            self._log("WARN", "BCU: папка не найдена")
        self.bcu_update_tag = ""
        self.bcu_update_available.emit(None)
        self.bcu_changed.emit(False)

    def _job_install_bcu(self) -> None:
        if self._stop.is_set():
            return
        if bcu.is_installed():
            available, tag = bcu.update_available()
            if not available:
                self._log("INFO", "BCU уже последней версии")
                self._notify("info", "Zapret Manager", "BCU уже последней версии")
                self.bcu_update_tag = ""
                self.bcu_update_available.emit(None)
                return
        self._download_cancel.clear()
        self._log("INFO", "BCU: поиск портативной версии на GitHub…")
        try:
            release = bcu.fetch_portable()
            size_mb = release.size / (1024 * 1024)
            self._log(
                "INFO",
                f"BCU: {release.tag}, {release.asset_name} ({size_mb:.0f} МБ)",
            )

            def progress(received: int, total: int) -> None:
                self.download_progress.emit(
                    {
                        "kind": "bcu",
                        "received": received,
                        "total": total or release.size,
                        "label": f"BCU {release.tag}",
                    }
                )

            bcu.install(
                release,
                self._log,
                progress=progress,
                should_cancel=self._download_cancel.is_set,
            )
        except Exception as exc:  # noqa: BLE001
            cancelled = "отменено" in str(exc).lower()
            self._log("WARN" if cancelled else "ERROR", f"BCU: {exc}")
            if not cancelled:
                self._notify("error", "Zapret Manager", f"BCU: {exc}")
            self.download_progress.emit({"kind": "bcu", "done": True, "cancelled": cancelled})
            self.bcu_changed.emit(bcu.is_installed())
            return
        self.download_progress.emit({"kind": "bcu", "done": True})
        self._notify("info", "Zapret Manager", "Bulk Crap Uninstaller установлен")
        self.bcu_changed.emit(True)
        self.check_bcu_update()

    def _job_install_discord(self) -> None:
        if self._stop.is_set():
            return
        if discord.is_installed():
            self._log("INFO", "Discord уже установлен")
            self._notify("info", "Zapret Manager", "Discord уже установлен")
            self.discord_changed.emit(True)
            return
        self._download_cancel.clear()
        self._log("INFO", "Discord: подготовка установки…")
        try:

            def progress(received: int, total: int) -> None:
                self.download_progress.emit(
                    {
                        "kind": "discord",
                        "received": received,
                        "total": total,
                        "label": "Discord",
                    }
                )

            discord.install(
                self._log,
                progress=progress,
                should_cancel=self._download_cancel.is_set,
            )
        except Exception as exc:  # noqa: BLE001
            cancelled = "отменено" in str(exc).lower()
            self._log("WARN" if cancelled else "ERROR", f"Discord: {exc}")
            if not cancelled:
                self._notify("error", "Zapret Manager", f"Discord: {exc}")
            self.download_progress.emit(
                {"kind": "discord", "done": True, "cancelled": cancelled}
            )
            self.discord_changed.emit(discord.is_installed())
            return
        self.download_progress.emit({"kind": "discord", "done": True})
        self._notify("info", "Zapret Manager", "Discord установлен")
        self.discord_changed.emit(True)

    def _job_install_gearup(self) -> None:
        if self._stop.is_set():
            return
        if gearup.is_installed():
            self._log("INFO", "GearUP Booster уже установлен")
            self.gearup_changed.emit(True)
            return
        self._download_cancel.clear()
        self._log("INFO", "GearUP: подготовка установки…")
        try:

            def progress(received: int, total: int) -> None:
                self.download_progress.emit(
                    {
                        "kind": "gearup",
                        "received": received,
                        "total": total or 35_500_000,
                        "label": "GearUP Booster",
                    }
                )

            gearup.install(
                self._log,
                progress=progress,
                should_cancel=self._download_cancel.is_set,
            )
        except Exception as exc:  # noqa: BLE001
            cancelled = "отменено" in str(exc).lower()
            self._log("WARN" if cancelled else "ERROR", f"GearUP: {exc}")
            if not cancelled:
                self._notify("error", "Zapret Manager", f"GearUP: {exc}")
            self.download_progress.emit(
                {"kind": "gearup", "done": True, "cancelled": cancelled}
            )
            self.gearup_changed.emit(gearup.is_installed())
            return
        self.download_progress.emit({"kind": "gearup", "done": True})
        self._notify("info", "Zapret Manager", "GearUP Booster установлен")
        self.gearup_changed.emit(True)

    def _job_install_netch(self) -> None:
        if self._stop.is_set():
            return
        self._download_cancel.clear()
        self._log("INFO", "Netch: подготовка установки…")
        try:

            def progress(received: int, total: int) -> None:
                self.download_progress.emit(
                    {
                        "kind": "netch",
                        "received": received,
                        "total": total or 53_300_000,
                        "label": "Netch",
                    }
                )

            netch.install(
                self._log,
                progress=progress,
                should_cancel=self._download_cancel.is_set,
            )
        except Exception as exc:  # noqa: BLE001
            cancelled = "отменено" in str(exc).lower()
            self._log("WARN" if cancelled else "ERROR", f"Netch: {exc}")
            if not cancelled:
                self._notify("error", "Zapret Manager", f"Netch: {exc}")
            self.download_progress.emit(
                {"kind": "netch", "done": True, "cancelled": cancelled}
            )
            self.netch_changed.emit(netch.is_installed())
            return
        self.download_progress.emit({"kind": "netch", "done": True})
        self._notify("info", "Zapret Manager", "Netch установлен")
        self.netch_changed.emit(True)

    # ------------------------------------------------------------ YouTube WARP
    def set_youtube_proxy(self, enabled: bool) -> None:
        enabled = bool(enabled)
        self.config.update_settings(youtube_proxy_enabled=enabled)
        self._submit(
            "youtube-proxy",
            lambda: self._job_apply_youtube_proxy(enabled),
            dedupe=False,
        )

    def _job_apply_youtube_proxy(self, enabled: bool, notify: bool = True) -> None:
        if self._stop.is_set():
            return
        if enabled:
            result = youtube_proxy.activate(log=self._log)
            ok = bool(result.get("ok"))
            message = str(result.get("message") or "")
            if ok:
                if notify or not self._youtube_proxy_was_active:
                    self._log("INFO", "YouTube через WARP: " + message)
                if notify:
                    self._notify(
                        "info",
                        "Zapret Manager",
                        "YouTube идёт через Cloudflare WARP. Перезапустите браузер.",
                    )
                self._youtube_proxy_was_active = True
                self._youtube_proxy_fail_streak = 0
            else:
                self._log(
                    "WARN" if notify else "DEBUG", "YouTube через WARP: " + message
                )
                if notify:
                    if result.get("available") is False:
                        self._notify(
                            "warning",
                            "Zapret Manager",
                            "Встроенный WARP-клиент usque не найден. "
                            "Переустановите Zapret Manager.",
                        )
                    else:
                        self._notify(
                            "warning",
                            "Zapret Manager",
                            "WARP недоступен — YouTube идёт напрямую.",
                        )
                self._youtube_proxy_was_active = False
            self.youtube_proxy_status = youtube_proxy.status()
            self.youtube_proxy_status["message"] = message
            self.youtube_proxy_changed.emit(self.youtube_proxy_status)
            return

        youtube_proxy.deactivate(self._log)
        self._youtube_proxy_was_active = False
        self._youtube_proxy_fail_streak = 0
        self.youtube_proxy_status = youtube_proxy.status()
        self.youtube_proxy_status["message"] = "Выключено"
        self._log("INFO", "YouTube через WARP выключен")
        self.youtube_proxy_changed.emit(self.youtube_proxy_status)

    def _job_check_youtube_proxy(self) -> None:
        if self._stop.is_set():
            return
        if not self.config.settings.youtube_proxy_enabled:
            return
        if youtube_proxy.is_active():
            if youtube_proxy.probe(timeout=6.0):
                self._youtube_proxy_fail_streak = 0
                return
            self._youtube_proxy_fail_streak += 1
            if self._youtube_proxy_fail_streak < 2:
                return
            self._youtube_proxy_fail_streak = 0
            youtube_proxy.deactivate(self._log)
            self._youtube_proxy_was_active = False
            self._log("WARN", "WARP-прокси не отвечает — YouTube переключён напрямую")
            self._notify(
                "warning",
                "Zapret Manager",
                "WARP не отвечает — YouTube идёт напрямую.",
            )
            self.youtube_proxy_status = youtube_proxy.status()
            self.youtube_proxy_status["message"] = "WARP не отвечает — YouTube напрямую"
            self.youtube_proxy_changed.emit(self.youtube_proxy_status)
            return
        if not youtube_proxy.is_installed():
            return
        now = time.monotonic()
        if now - self._youtube_proxy_last_try < 300:
            return
        self._youtube_proxy_last_try = now
        self._job_apply_youtube_proxy(True, notify=False)

    def export_diagnostics(self, destination: Path) -> None:
        self._submit(
            "diagnostics",
            lambda: self._job_export_diagnostics(destination),
            dedupe=True,
        )

    def _job_export_diagnostics(self, destination: Path) -> None:
        try:
            diagnostics.build_diagnostics(
                destination,
                self.config.path,
                self.root,
                self.strategies,
                self.zapret_version,
            )
        except Exception as exc:  # noqa: BLE001
            self._log("ERROR", f"Диагностика: {exc}")
            self._notify("error", "Zapret Manager", f"Не удалось собрать диагностику: {exc}")
            return
        self._log("INFO", f"Диагностика сохранена: {destination}")
        self._notify("info", "Zapret Manager", f"Диагностика сохранена: {destination}")

    def update_all(self) -> None:
        """Проверить и обновить zapret, затем сам Zapret Manager."""
        self._submit("update-all", self._job_update_all, dedupe=True)

    def _job_update_all(self) -> None:
        if self._stop.is_set():
            return
        zapret_updated = False
        if self.root is None:
            self._log("WARN", "Обновление: папка zapret не найдена — пропускаю")
        else:
            try:
                release = updater.fetch_latest()
            except Exception as exc:  # noqa: BLE001
                self._log("WARN", f"Обновление: не удалось проверить zapret: {exc}")
            else:
                if updater.is_newer(release.tag, self.zapret_version):
                    self.latest_release = release
                    self._log(
                        "INFO",
                        f"Обновление zapret: {self.zapret_version or '—'} → {release.tag}",
                    )
                    zapret_updated = self._job_install_update(
                        release.tag, benchmark=False
                    )
                else:
                    self._log(
                        "INFO",
                        f"zapret обновлён: {self.zapret_version or 'неизвестно'} "
                        f"(на GitHub {release.tag})",
                    )

        try:
            manager = selfupdate.fetch_latest()
        except Exception as exc:  # noqa: BLE001
            self._log("WARN", f"Обновление менеджера: {exc}")
            if not zapret_updated:
                self._notify(
                    "warning",
                    "Zapret Manager",
                    f"Проверка обновлений не удалась: {exc}",
                )
            return
        if not updater.is_newer(manager.tag, APP_VERSION):
            self.manager_release = None
            self.manager_update_available.emit(None)
            self._log("INFO", f"Менеджер обновлён: {APP_VERSION} (на GitHub {manager.tag})")
            if not zapret_updated:
                self._notify(
                    "info",
                    "Zapret Manager",
                    f"Обновлений нет: {APP_VERSION}",
                )
            return
        self.manager_release = manager
        self._log(
            "INFO",
            f"Доступно обновление менеджера: {APP_VERSION} → {manager.tag}",
        )
        self.manager_update_available.emit(
            {"tag": manager.tag, "page_url": manager.page_url}
        )
        if not selfupdate.can_update():
            self._notify(
                "warning",
                "Zapret Manager",
                f"Менеджер {manager.tag} доступен, но самообновление работает "
                "только для установленного exe",
            )
            return
        self._notify(
            "info", "Zapret Manager", f"Обновляю менеджер до {manager.tag}…"
        )
        self._job_install_manager()

    def restore_backup(self) -> None:
        self._submit("restore", self._job_restore_backup, dedupe=True)

    def restore_backup_path(self, backup: Path) -> None:
        self._submit(
            "restore", lambda: self._job_restore_backup(backup), dedupe=True
        )

    def list_backups(self) -> list[Path]:
        return updater.list_backups(paths.data_dir() / "backup")

    def _rollback_zapret(self, backup: Path, reason: str) -> bool:
        if self.root is None:
            return False
        self.winws.kill_all("откат обновления")
        try:
            messages = updater.restore_backup(self.root, backup)
        except Exception as exc:  # noqa: BLE001
            self._log("ERROR", f"Авто-откат не удался: {exc}")
            self._notify("error", "Zapret Manager", f"Авто-откат не удался: {exc}")
            return False
        for message in messages:
            self._log("INFO", message)
        detected = updater.detect_local_version(self.root)
        if detected:
            self.config.zapret_version = detected
            self.zapret_version_changed.emit(detected)
        self.current = None
        self.strategy_changed.emit("")
        self.rescan()
        self._prepare_lists()
        self._log("WARN", f"Выполнен откат zapret: {reason}")
        self._notify(
            "warning",
            "Zapret Manager",
            f"Обновление откатено: {reason}. Восстановлена резервная копия.",
        )
        last = self._strategy_by_key(self.config.last_strategy)
        if last is not None:
            self._submit(
                "rollback-run",
                lambda: self._job_switch(last.key),
                dedupe=True,
            )
        return True

    def _job_restore_backup(self, backup: Path | None = None) -> None:
        if self.root is None or self._stop.is_set():
            return
        backups = updater.list_backups(paths.data_dir() / "backup")
        if not backups and backup is None:
            self._log("WARN", "Резервных копий zapret не найдено")
            self._notify("warning", "Zapret Manager", "Резервных копий zapret не найдено")
            return
        chosen = backup or backups[0]
        self._cancel.clear()
        self._set_status(STATUS_TESTING, "Восстановление резервной копии zapret…")
        self.winws.kill_all("восстановление резервной копии")
        try:
            messages = updater.restore_backup(self.root, chosen)
        except Exception as exc:  # noqa: BLE001
            self._log("ERROR", f"Восстановление не удалось: {exc}")
            self._set_status(STATUS_ERROR, f"Восстановление не удалось: {exc}")
            return
        for message in messages:
            self._log("INFO", message)
        self.rescan()
        self._prepare_lists()
        self._notify("info", "Zapret Manager", "Резервная копия zapret восстановлена")
        self._job_benchmark(self.config.settings.quick_search, "восстановление копии")

    def check_telegram_proxy(self, text: str | None = None) -> None:
        value = self.config.telegram_proxy if text is None else text
        self._submit(
            "telegram-check", lambda: self._job_check_telegram(value), dedupe=True
        )

    def _job_check_telegram(self, text: str) -> None:
        link = telegram.parse_proxy(text)
        if link is None:
            self.telegram_status.emit(
                "error",
                "Не удалось разобрать ссылку. Пример: "
                "tg://proxy?server=HOST&port=443&secret=SECRET",
            )
            return
        self._log("INFO", f"Проверка прокси Telegram: {link.host}:{link.port}")
        ok, message = telegram.check_proxy(link)
        self._log("INFO" if ok else "WARN", message)
        self.telegram_status.emit("info" if ok else "error", message)

    def ratings_view(self) -> list[RatingRow]:
        if not self.strategies:
            return []
        ratings = self.config.ratings
        rows: list[RatingRow] = []
        for strategy in self.strategies:
            raw = ratings.get(strategy.key)
            raw = raw if isinstance(raw, dict) else {}
            success = raw.get("success_rate")
            score = raw.get("score")
            rows.append(
                RatingRow(
                    key=strategy.key,
                    name=strategy.name,
                    ok=bool(raw.get("ok")),
                    success_rate=float(success) if isinstance(success, (int, float)) else None,
                    avg_ms=int(raw["avg_ms"]) if isinstance(raw.get("avg_ms"), int) else None,
                    score=int(score) if isinstance(score, (int, float)) else None,
                    tested_at=str(raw.get("tested_at") or ""),
                    error=str(raw.get("error") or ""),
                )
            )
        # Последние успешные подключения — сверху, затем остальные рабочие,
        # затем сбойные (по времени последней проверки).
        current_key = self.current.key if self.current else self.config.last_strategy
        rows.sort(
            key=lambda row: (
                1 if row.key == current_key else 0,
                1 if row.ok else 0,
                row.tested_at or "",
            ),
            reverse=True,
        )
        return rows

    def strategies_ranked(self) -> list[Strategy]:
        """Стратегии в порядке таблицы: последняя успешная и рабочие сверху."""
        order = {row.key: index for index, row in enumerate(self.ratings_view())}
        fallback = len(order)
        return sorted(self.strategies, key=lambda item: order.get(item.key, fallback))

    # -------------------------------------------------------------- strategies
    def _strategy_by_key(self, key: str) -> Strategy | None:
        for strategy in self.strategies:
            if strategy.key == key:
                return strategy
        return None

    def _ordered_candidates(self, skip: str | None = None) -> list[Strategy]:
        result: list[Strategy] = []
        seen: set[str] = set()

        def add(strategy: Strategy | None) -> None:
            if strategy is None or strategy.key in seen:
                return
            if skip and strategy.key == skip:
                return
            seen.add(strategy.key)
            result.append(strategy)

        add(self._strategy_by_key(self.config.last_strategy))
        for key, _ in self.config.working_ranked():
            add(self._strategy_by_key(key))
        for strategy in self.strategies:
            add(strategy)
        return result

    # ------------------------------------------------------------- core checks
    SERVICE_GROUPS = ("discord", "youtube", "telegram", "whatsapp", "instagram")
    REQUIRED_COMPONENTS = {
        "discord": ("Discord API", "Discord Gateway", "Discord CDN"),
        "youtube": ("YouTube", "YouTube Images", "YouTube Video CDN", "YouTube Video Data"),
        "telegram": ("Telegram Web", "Telegram t.me", "Telegram API", "Telegram MTProto"),
        "whatsapp": ("WhatsApp Web", "WhatsApp Media", "WhatsApp Static"),
        "instagram": ("Instagram", "Instagram CDN"),
    }

    def _ingest_report(self, report: probes.Report | None) -> None:
        """Обновляет свежие результаты компонентов, не затирая полную проверку быстрой."""
        if report is None:
            return
        now = time.monotonic()
        for item in report.results:
            if item.group in ("discord", "youtube", "whatsapp", "instagram"):
                service = item.group
            elif item.group in ("telegram", "telegram_mtproto"):
                service = "telegram"
            else:
                continue
            self._components.setdefault(service, {})[item.name] = {
                "state": item.state,
                "ms": item.ms,
                "error": item.error,
                "error_code": item.error_code,
                "detail": item.error or (
                    f"{item.ms} мс" if item.ms is not None else ""
                ),
                "at": now,
            }

    def _service_states(self) -> dict[str, dict[str, Any]]:
        now = time.monotonic()
        proxy_set = bool(self.config.telegram_proxy)
        result: dict[str, dict[str, Any]] = {}
        for service in self.SERVICE_GROUPS:
            required = list(self.REQUIRED_COMPONENTS.get(service, ()))
            if service == "telegram" and proxy_set:
                required = [name for name in required if name != "Telegram MTProto"]
            components: dict[str, dict[str, Any]] = {}
            for name in required:
                data = self._components.get(service, {}).get(name)
                ttl = 900.0 if name in (
                    "YouTube Video CDN", "YouTube Video Data", "Telegram MTProto"
                ) else 420.0
                if not data or now - float(data.get("at") or 0.0) > ttl:
                    state = health.HealthState.UNKNOWN.value
                    detail = "нет свежих данных"
                    ms = None
                else:
                    state = str(data.get("state") or health.HealthState.UNKNOWN.value)
                    detail = str(data.get("detail") or "")
                    ms = data.get("ms")
                components[name] = {"state": state, "detail": detail, "ms": ms}
            combined = health.combine([item["state"] for item in components.values()])
            failed = [n for n, c in components.items() if c["state"] == health.HealthState.FAILED.value]
            unknown = [n for n, c in components.items() if c["state"] == health.HealthState.UNKNOWN.value]
            if combined == health.HealthState.HEALTHY:
                detail = "все компоненты работают"
            elif unknown and not failed:
                detail = "нет данных: " + ", ".join(unknown)
            elif failed:
                detail = "сбой: " + ", ".join(failed)
            else:
                detail = "частично работает"
            if service == "telegram" and proxy_set:
                detail += " · MTProto через прокси"
            result[service] = {
                "state": combined.value,
                "detail": detail,
                "components": components,
            }
        return result

    def _record(self, strategy: Strategy, report: probes.Report | None, ok: bool) -> None:
        if report is None:
            return
        errors = "; ".join(
            f"{item.name}: {item.error or item.status or item.state or 'fail'}"
            for item in report.failures()
        )
        video_items = [item for item in report.results if item.url in probes.VIDEO_TAGS]
        video_ok: bool | None = None
        if video_items:
            video_ok = any(
                item.state == health.HealthState.HEALTHY.value for item in video_items
            )
        discord_items = [item for item in report.results if item.group == "discord"]
        discord_ok: bool | None = None
        if discord_items:
            discord_state = report.group_state("discord")
            discord_ok = discord_state != health.HealthState.FAILED.value
        sample = {
            "ok": bool(ok),
            "rate": round(report.success_rate, 3),
            "avg_ms": report.avg_ms,
            "video_ok": video_ok,
            "discord_ok": discord_ok,
            "error": errors[:400],
            "network": network.current_network_key(),
        }
        self.config.record_sample(strategy.key, sample, connection=bool(ok))
        self.ratings_changed.emit(self.ratings_view())

    def _record_start_failure(self, strategy: Strategy, error: str) -> None:
        self.config.record_sample(
            strategy.key,
            {
                "ok": False,
                "rate": 0.0,
                "error": error[:400],
                "network": network.current_network_key(),
            },
        )
        self.ratings_changed.emit(self.ratings_view())

    def _missing_services(self, report: probes.Report | None) -> list[str]:
        if report is None:
            return []
        missing = report.missing_services()
        # Если в Telegram настроен прокси, прямой MTProto-пробник всё равно
        # не пройдёт — не показываем это как «недоступно».
        if self.config.telegram_proxy:
            missing = [name for name in missing if name != "Telegram MTProto"]
        return missing

    def _missing_hints(self, missing: list[str]) -> str:
        hints: list[str] = []
        for name in missing:
            if name == "Telegram MTProto":
                hints.append(
                    "Telegram MTProto (десктоп) — нужен VPN или MTProto/SOCKS-прокси "
                    "(Настройки → Telegram)"
                )
            elif name == "Telegram Web":
                hints.append(
                    "Telegram Web — проверьте hosts для Telegram (Настройки → Hosts)"
                )
            elif name in ("WhatsApp", "Instagram"):
                hints.append(
                    f"{name} — попробуйте другую стратегию или VPN "
                    "(Настройки → дополнительные сервисы)"
                )
        return "; ".join(dict.fromkeys(hints)) or "попробуйте другую стратегию"

    def _service_note(self, report: probes.Report | None) -> str:
        missing = self._missing_services(report)
        return (" · нет: " + ", ".join(missing)) if missing else ""

    def _publish_services(self, report: probes.Report | None = None) -> None:
        self._ingest_report(report)
        states = self._service_states()
        self.services_changed.emit(states)
        self._diag_latest["services"] = states

    def _refresh_activity(self) -> dict[str, Any]:
        settings = self.config.settings
        manual = bool(settings.protect_manual)
        if settings.protect_active or manual:
            status = activity.detect(manual=manual)
        else:
            status = {"protected": False, "reasons": [], "manual": False}
        self._activity_status = status
        return status

    def _process_service_health(self, report: probes.Report) -> list[str]:
        """Независимые счётчики сбоев, подтверждение и запуск восстановления."""
        self._ingest_report(report)
        states = self._service_states()
        settings = self.config.settings
        now = time.monotonic()
        to_recover: list[str] = []
        any_pending = False
        for service in ("discord", "youtube"):
            info = states.get(service) or {}
            comps = info.get("components") or {}
            failed = [
                name for name, comp in comps.items()
                if comp.get("state") == health.HealthState.FAILED.value
            ]
            was = self._service_fail_counts.get(service, 0)
            if failed:
                count = was + 1
                self._service_fail_counts[service] = count
                if count == 1:
                    self._log(
                        "WARN",
                        f"{service}: сбой компонентов ({', '.join(failed)}) — "
                        f"подтверждаю поверкой ({count}/{settings.fail_threshold})",
                    )
                else:
                    self._log(
                        "DEBUG",
                        f"{service}: сбой подтверждён ({count}/{settings.fail_threshold})",
                    )
                if count >= settings.fail_threshold:
                    self._service_fail_counts[service] = 0
                    to_recover.append(service)
                else:
                    any_pending = True
            else:
                if was:
                    self._log("INFO", f"{service}: сбой снят, компоненты снова доступны")
                self._service_fail_counts[service] = 0
        if any_pending:
            delay = settings.confirm_retry_delay
            self._confirm_at = min(
                self._confirm_at or (now + delay), now + delay
            )
        else:
            self._confirm_at = 0.0
        self._publish_services(None)
        if to_recover:
            self._trigger_recovery(to_recover)
        return to_recover

    def _trigger_recovery(self, services: list[str]) -> None:
        if self._recovery_in_progress or self._stop.is_set():
            return
        status = self._refresh_activity()
        if status.get("protected") and self._check_running():
            self._deferred_recovery = True
            self._log(
                "WARN",
                "Подтверждён сбой " + ", ".join(services)
                + ", но активна защита соединения ("
                + activity.describe(status) + ") — переключение отложено",
            )
            return
        self._deferred_recovery = False
        self._handle_failure("подтверждён сбой: " + ", ".join(services))

    def _activate(self, strategy: Strategy, report: probes.Report | None = None) -> None:
        self.current = strategy
        self.config.last_strategy = strategy.key
        self._fail_streak = 0
        self._video_fail_streak = 0
        self._retry_at = 0.0
        self._last_switch_at = time.monotonic()
        self._switch_backoff = 0
        self._service_fail_counts.clear()
        self._confirm_at = 0.0
        self._deferred_recovery = False
        self._last_success_at = datetime.now().isoformat(timespec="seconds")
        self._last_failure_reason = ""
        self.strategy_changed.emit(strategy.name)
        detail = STATUS_LABELS[STATUS_ACTIVE]
        if report is not None:
            missing = self._missing_services(report)
            detail = f"Discord и YouTube доступны · {report.summary()}{self._service_note(report)}"
            recovered = [name for name in self._missing_notified if name not in missing]
            for name in recovered:
                self._missing_notified.discard(name)
                self._log("INFO", f"Сервис снова доступен: {name}")
            new_missing = [name for name in missing if name not in self._missing_notified]
            if new_missing:
                if "Telegram MTProto" in new_missing and not self.config.settings.ipset_mode:
                    hint_note = (
                        "Telegram MTProto: можно включить IPSet-режим, иначе нужен "
                        "VPN/MTProto-прокси (Настройки → Telegram)"
                    )
                else:
                    hint_note = ""
                hints = self._missing_hints(new_missing)
                if hint_note:
                    hints = hint_note + ("; " + hints if hints and hints != "попробуйте другую стратегию" else "")
                self._log("WARN", "Недоступны: " + ", ".join(new_missing) + " — " + hints)
                self._missing_notified.update(new_missing)
            elif missing:
                self._log("DEBUG", "Недоступны (без изменений): " + ", ".join(missing))
            self._publish_services(report)
        self._set_status(STATUS_ACTIVE, detail)

    def _check_running(self) -> bool:
        return self.winws.is_running()

    def _try_strategy(
        self, strategy: Strategy, full: bool = True, accept_partial: bool = False
    ) -> bool:
        """Запускает и проверяет стратегию. При успехе активирует её."""
        if self._stop.is_set() or self._cancel.is_set():
            return False
        settings = self.config.settings
        self._set_status(STATUS_TESTING, f"Проверка «{strategy.name}»")
        try:
            self.winws.start(strategy)
        except WinwsError as exc:
            self._log("ERROR", f"{strategy.name}: {exc}")
            if exc.tail:
                self._log("DEBUG", exc.tail)
            self._record_start_failure(strategy, str(exc))
            return False

        if not self._sleep(settings.bench_wait):
            self.winws.stop()
            return False

        if not self._check_running():
            code = self.winws.poll()
            tail = self.winws.tail()
            error = f"winws.exe завершился (код {code})"
            self._log("WARN", f"{strategy.name}: {error}")
            if tail:
                self._log("DEBUG", tail)
            self._record_start_failure(strategy, f"{error}. {tail}")
            self.winws.stop()
            return False

        if not probes.base_internet_ok():
            self._log("WARN", "Нет базового интернета — проверка целей пропущена")
            self.current = strategy
            self.strategy_changed.emit(strategy.name)
            self._set_status(
                STATUS_NO_INTERNET,
                "Нет доступа к интернету — обход ожидает сеть",
            )
            return True

        report = probes.check_targets(
            self.root,
            settings.request_timeout,
            full=full,
            include_extra=settings.extra_services,
        )
        ok = report.ok(settings.min_success_rate)
        self._record(strategy, report, ok)
        self._log(
            "INFO" if ok else "WARN",
            f"{strategy.name}: {report.summary()} — {'рабочая' if ok else 'не прошла'}",
        )
        for failure in report.failures()[:4]:
            self._log("DEBUG", f"  {failure.name}: {failure.error or failure.status}")
        if not ok and not accept_partial:
            self._log("DEBUG", self.winws.tail())
            self.winws.stop()
            return False
        if not ok:
            self._log(
                "WARN",
                f"{strategy.name}: запущена как лучшая частичная — {report.summary()}",
            )

        self._activate(strategy, report)
        return True

    # -------------------------------------------------------------------- jobs
    def _prepare_lists(self) -> None:
        """Домены сервисов в user-список + режим IPSet перед запуском winws."""
        if self.root is None:
            return
        settings = self.config.settings
        blocked_gear = [
            d for d in settings.custom_sites if gearup.is_gearup_domain(d)
        ]
        if blocked_gear:
            allowed_sites = [
                d for d in settings.custom_sites if d not in blocked_gear
            ]
            self.config.update_settings(custom_sites=allowed_sites)
            self._log(
                "WARN",
                "Из обхода убраны домены GearUP (работают через hosts): "
                + ", ".join(blocked_gear),
            )
            settings = self.config.settings
        if settings.extra_services:
            message = service_lists.ensure_service_domains(self.root)
            if message:
                self._log("INFO", message)
        message = service_lists.ensure_exclude_domains(self.root)
        if message:
            self._log("INFO", message)
        message = service_lists.set_rutracker(self.root, settings.rutracker)
        if message:
            self._log("INFO", message)
        message = service_lists.set_custom_sites(self.root, settings.custom_sites)
        if message:
            self._log("INFO", message)
        message = service_lists.set_excluded_sites(
            self.root, settings.excluded_sites
        )
        if message:
            self._log("INFO", message)
        message = service_lists.set_youtube_ws(self.root, settings.youtube_ws)
        if message:
            self._log("INFO", message)
        server = settings.minecraft_server.strip()
        if server:
            parsed = probes.parse_server_address(server)
            if parsed:
                message = service_lists.ensure_exclude_domains(
                    self.root, (parsed[0],)
                )
                if message:
                    self._log("INFO", message)
        message = service_lists.set_ipset_mode(self.root, settings.ipset_mode)
        if message:
            self._log("INFO", message)
        # Основные сервисы (YouTube/Discord) нельзя исключать из обхода.
        allowed, blocked = service_lists.filter_excluded_sites(
            settings.excluded_sites
        )
        if blocked:
            self.config.update_settings(excluded_sites=allowed)
            self._log(
                "WARN",
                "Убраны из исключений основные сервисы: " + ", ".join(blocked),
            )
        message = service_lists.strip_core_exclusions(self.root)
        if message:
            self._log("WARN", message)
        for message in service_lists.ensure_required_domains(self.root):
            self._log("INFO", message)
        message = service_lists.cleanup_general_user(self.root)
        if message:
            self._log("INFO", message)

    def _apply_force_tcp(self) -> None:
        browsers = quic_block.detect_browsers()
        if browsers:
            self._log(
                "DEBUG",
                "Force TCP: браузеры — " + ", ".join(name for name, _ in browsers),
            )
        quic_block.apply(self.config.settings.force_tcp, self._log)

    def _prune_winws_logs(self) -> None:
        settings = self.config.settings
        removed = prune_logs(
            paths.logs_dir(),
            keep_days=settings.log_keep_days,
            total_mb=settings.log_total_mb,
            winws_keep=100,
            winws_keep_days=settings.log_keep_days,
            crash_keep=20,
            crash_days=30,
            archive=settings.log_archive,
        )
        total = sum(removed.values())
        if total:
            self._log("DEBUG", f"Логи: удалено файлов — {total}")
        self._last_log_prune = time.monotonic()

    def _job_check_dns(self) -> None:
        try:
            results = dns_check.check(5.0)
        except Exception as exc:  # noqa: BLE001
            self._log("DEBUG", f"DNS-проверка пропущена: {exc}")
            return
        messages = dns_check.warnings(results)
        self._last_dns_results = list(results)
        if messages:
            for message in messages:
                self._log("WARN", f"DNS: {message}")
            self._notify("warning", "Zapret Manager", f"DNS: {messages[0]}")
        else:
            self._log("DEBUG", "DNS: подмены не обнаружено")

    def _job_check_conflicts(self) -> None:
        items = conflicts.detect()
        messages = {message for level, message in items if level == "warn"}
        new = messages - self._conflict_seen
        for message in sorted(new):
            self._log("WARN", f"Конфликт сети: {message}")
        if new:
            first = sorted(new)[0]
            self._notify(
                "warning",
                "Zapret Manager",
                f"Обнаружен сторонний VPN/TUN: {first}. Остановите его для стабильной работы.",
            )
        self._conflict_seen = messages
        self._last_conflict_check = time.monotonic()

    def check_sites(self) -> None:
        self._submit("sites-check", self._job_check_sites, dedupe=True)

    def set_site_probe_enabled(self, domain: str, enabled: bool) -> None:
        """Включает/отключает мониторинг доступности конкретного сайта."""
        site = str(domain or "").strip().lower()
        if not site:
            return
        current = list(self.config.settings.no_probe_sites)
        if enabled:
            if site in current:
                current.remove(site)
        elif site not in current:
            current.append(site)
        self.config.update_settings(no_probe_sites=current)
        self._log(
            "INFO",
            f"Мониторинг сайта {site}: " + ("включён" if enabled else "отключён"),
        )
        if not enabled:
            self._site_last_fail.pop(site, None)
            self.site_status.pop(site, None)
            self.site_status_changed.emit(dict(self.site_status))
        else:
            self._submit("sites-check", self._job_check_sites, dedupe=True)

    def _job_check_sites(self) -> None:
        settings = self.config.settings
        disabled = set(settings.no_probe_sites)
        addresses = [
            site
            for site in list(settings.custom_sites) + list(settings.excluded_sites)
            if site not in disabled
        ]
        if not addresses:
            self.site_status = {}
            self.site_status_changed.emit({})
            self._last_site_check = time.monotonic()
            return
        statuses: dict[str, dict[str, Any]] = {}
        timeout = min(7.0, max(2.5, settings.request_timeout))
        for domain in addresses:
            ok, ms, detail, category = probes.check_site(domain, timeout, attempts=2)
            statuses[domain] = {
                "ok": ok,
                "ms": ms,
                "detail": detail,
                "category": category,
            }
            if not ok:
                key = f"{category}:{detail}"
                if self._site_last_fail.get(domain) != key:
                    self._log(
                        "WARN",
                        f"Сайт {domain}: недоступен — {detail} [{category}]",
                    )
                    self._site_last_fail[domain] = key
                else:
                    self._log(
                        "DEBUG",
                        f"Сайт {domain}: по-прежнему недоступен — {detail}",
                    )
            elif domain in self._site_last_fail:
                self._site_last_fail.pop(domain, None)
                ms_text = f" ({ms:.0f} мс)" if ms is not None else ""
                self._log("INFO", f"Сайт {domain}: снова доступен{ms_text} [{detail}]")
        for domain in list(self._site_last_fail):
            if domain not in statuses:
                self._site_last_fail.pop(domain, None)
        self.site_status = statuses
        self._last_site_check = time.monotonic()
        self.site_status_changed.emit(statuses)

    def _job_check_game_server(self) -> None:
        address = self.config.settings.minecraft_server.strip()
        if not address:
            self._last_game_check = time.monotonic()
            return
        timeout = min(10.0, max(3.0, self.config.settings.request_timeout))
        ok, ms, error = probes.check_game_server(address, timeout)
        if ok:
            self._log(
                "INFO",
                f"Игровой сервер {address}: доступен ({ms:.0f} мс)",
            )
            if self._game_server_ok is False:
                self._notify(
                    "info", "Zapret Manager", f"Сервер {address} снова доступен"
                )
        else:
            self._log("WARN", f"Игровой сервер {address}: недоступен — {error}")
            if self._game_server_ok is not False:
                self._notify(
                    "warning",
                    "Zapret Manager",
                    f"Сервер {address} недоступен: {error}",
                )
        self._game_server_ok = ok
        self._last_game_check = time.monotonic()
        self.game_server_status.emit(
            {"address": address, "ok": ok, "ms": ms, "error": error}
        )

    def _job_startup(self) -> None:
        if self.root is None or not self.strategies:
            self._set_status(STATUS_ERROR, "Нет доступных стратегий general*.bat")
            self._log("ERROR", "Нет доступных стратегий general*.bat")
            return

        self._set_status(STATUS_STARTING, "Подготовка окружения…")
        self._last_mono_tick = time.monotonic()
        self._last_net_key = network.current_network_key()
        self._service_fail_counts.clear()
        self._confirm_at = 0.0
        self._deferred_recovery = False
        self._last_full_check = 0.0
        self.winws.stop_conflicting_service()
        self.winws.kill_all("запуск приложения")
        self._prepare_lists()
        # Списки и режим YouTube WS могли измениться — пересобираем команды.
        self.rescan(announce=False)
        for warning in service_lists.build_warnings(self.root):
            self._log("WARN", warning)
        self._prune_winws_logs()
        youtube_proxy.cleanup_stale(self._log)
        if self.config.settings.youtube_proxy_enabled:
            self._submit(
                "youtube-proxy",
                lambda: self._job_apply_youtube_proxy(True, notify=False),
                dedupe=True,
            )
        self._apply_force_tcp()
        if self.config.recovered_from_backup:
            self._log("WARN", "config.json был повреждён — восстановлен из config.json.bak")
        self._job_check_conflicts()
        self._job_check_game_server()
        self._job_check_sites()
        self._submit("bcu-check", self._job_check_bcu, dedupe=True)
        if self.config.settings.extra_services or self.config.settings.youtube_proxy_enabled:
            self._submit("diagnostics-start", lambda: self._job_diagnostics("quick"), dedupe=True)
        if self.config.settings.autostart:
            ok, message = autostart.repair_if_needed()
            self._log("INFO" if ok else "WARN", f"Автозапуск: {message}")

        last = self._strategy_by_key(self.config.last_strategy)
        if last is not None:
            self._log("INFO", f"Пробую последнюю успешную стратегию: {last.name}")
            if self._try_strategy(last, full=True):
                return
            self._log("WARN", "Последняя стратегия не работает — запускаю перебор")

        self._job_benchmark(self.config.settings.quick_search, "старт")

    def _job_benchmark(self, quick: bool, reason: str) -> None:
        if self.root is None or not self.strategies:
            self._set_status(STATUS_ERROR, "Нет доступных стратегий general*.bat")
            return
        if self._stop.is_set():
            return

        if reason != "старт":
            status = self._refresh_activity()
            if status.get("protected"):
                phrase = activity.describe(status)
                self._log(
                    "WARN",
                    f"Перебор отложен: активна защита соединения ({phrase}). "
                    "Повтор через 5 минут.",
                )
                self._retry_at = time.monotonic() + 300
                self._notify(
                    "info",
                    "Zapret Manager",
                    f"Перебор отложен: {phrase}",
                )
                return

        settings = self.config.settings
        self._last_benchmark_ok = None
        self._set_status(STATUS_TESTING, f"Перебор стратегий ({reason})…")
        self._log(
            "INFO",
            f"Бенчмарк: режим {'быстрый' if quick else 'полный'}, причина: {reason}",
        )

        if not probes.base_internet_ok():
            self._log("WARN", "Бенчмарк отложен: нет базового интернета")
            self._set_status(
                STATUS_NO_INTERNET, "Нет доступа к интернету — проверка отложена"
            )
            self._retry_at = time.monotonic() + 60
            return

        self.winws.kill_all("бенчмарк")
        self._prepare_lists()
        self.current = None
        self.strategy_changed.emit("")

        candidates = [strategy for strategy in self._ordered_candidates() if strategy.valid]
        skipped = [strategy for strategy in self._ordered_candidates() if not strategy.valid]
        for strategy in skipped:
            self._log(
                "WARN",
                f"Стратегия «{strategy.name}» пропущена: "
                + "; ".join(strategy.validation_errors),
            )
        if not candidates:
            self._set_status(
                STATUS_ERROR, "Все стратегии невалидны — проверьте файлы zapret"
            )
            self._log("ERROR", "Все стратегии невалидны, запускать нечего")
            return
        total = len(candidates)
        working: list[tuple[Strategy, probes.Report]] = []
        partial: list[tuple[Strategy, probes.Report]] = []

        for index, strategy in enumerate(candidates, start=1):
            if self._stop.is_set() or self._cancel.is_set():
                break
            self.progress.emit(index, total, strategy.name)
            self._log("INFO", f"[{index}/{total}] {strategy.name}")

            running = False
            keep_running = False
            try:
                self.winws.start(strategy)
                running = True
                if not self._sleep(settings.bench_wait):
                    break
                if not self._check_running():
                    tail = self.winws.tail()
                    error = f"winws.exe завершился (код {self.winws.poll()})"
                    self._log("WARN", f"  {error}")
                    if tail:
                        self._log("DEBUG", tail)
                    self._record_start_failure(strategy, f"{error}. {tail}")
                    continue

                fast = probes.check_targets(
                    self.root, settings.request_timeout, full=False
                )
                if not fast.critical_ok:
                    self._record(strategy, fast, False)
                    self._log("WARN", f"  быстрая проверка не пройдена: {fast.summary()}")
                    # Запоминаем как запасной вариант: если ни одна стратегия
                    # не пройдёт полностью, запустим лучшую частичную.
                    partial.append((strategy, fast))
                    continue

                report = probes.check_targets(
                    self.root,
                    settings.request_timeout,
                    full=True,
                    include_extra=settings.extra_services,
                )
                ok = report.ok(settings.min_success_rate)
                self._record(strategy, report, ok)
                self._log(
                    "INFO" if ok else "WARN",
                    f"  {report.summary()} — {'OK' if ok else 'частично'}",
                )

                if ok:
                    working.append((strategy, report))
                    if quick:
                        self._log("INFO", "Быстрый поиск: найдена рабочая стратегия")
                        keep_running = True
                        self._activate(strategy, report)
                        self.progress.emit(index, total, strategy.name)
                        self._last_benchmark_ok = True
                        return
                else:
                    partial.append((strategy, report))
            except WinwsError as exc:
                self._log("ERROR", f"  {exc}")
                self._record_start_failure(strategy, str(exc))
            except Exception as exc:  # noqa: BLE001
                self._log("ERROR", f"  непредвиденная ошибка: {exc}")
                self._record_start_failure(strategy, str(exc))
            finally:
                if running and not keep_running:
                    self.winws.stop()

        if self._stop.is_set() or self._cancel.is_set():
            if self._cancel.is_set() and not self._stop.is_set():
                self.winws.stop()
                self._set_status(STATUS_STOPPED, "Перебор отменён")
            return

        working.sort(key=lambda item: item[1].score, reverse=True)
        partial.sort(key=lambda item: item[1].score, reverse=True)

        for strategy, report in working:
            self._log("INFO", f"Закрепляю стратегию: {strategy.name} ({report.summary()})")
            self.winws.kill_all("фиксация стратегии")
            if self._try_strategy(strategy, full=True):
                self._notify("info", "Zapret Manager", f"Выбрана стратегия: {strategy.name}")
                self._last_benchmark_ok = True
                return
            self._log("WARN", f"Не удалось повторно запустить «{strategy.name}»")

        if partial:
            strategy, report = partial[0]
            self._log(
                "WARN", f"Полностью рабочих нет. Пробую лучшую частичную: {strategy.name}"
            )
            self.winws.kill_all("частичная стратегия")
            if self._try_strategy(strategy, full=True, accept_partial=True):
                self._set_status(
                    STATUS_ERROR,
                    f"Стратегия «{strategy.name}» работает не полностью",
                )
                self._notify(
                    "warning",
                    "Zapret Manager",
                    "Ни одна стратегия не прошла полную проверку. "
                    "Запущена лучшая из частичных.",
                )
                self._last_benchmark_ok = True
                return

        self._last_benchmark_ok = False
        self._log("ERROR", "Ни одна стратегия не заработала")
        self._set_status(
            STATUS_ERROR,
            "Ни одна стратегия не работает. Повтор через 90 секунд",
        )
        self._retry_at = time.monotonic() + 90
        self._notify(
            "error",
            "Zapret Manager",
            "Не удалось подобрать рабочую стратегию. Проверьте интернет, "
            "DNS (например, 1.1.1.1/8.8.8.8) и права администратора.",
        )

    def _job_switch(self, key: str) -> None:
        strategy = self._strategy_by_key(key)
        if strategy is None:
            self._log("ERROR", f"Стратегия не найдена: {key}")
            return
        self._set_status(STATUS_TESTING, f"Запуск «{strategy.name}»")
        self.winws.kill_all("ручной выбор")
        try:
            self.winws.start(strategy)
        except WinwsError as exc:
            self._log("ERROR", str(exc))
            self._record_start_failure(strategy, str(exc))
            self._set_status(STATUS_ERROR, f"Не удалось запустить «{strategy.name}»")
            return
        if not self._sleep(self.config.settings.bench_wait):
            self.winws.stop()
            return
        if not self._check_running():
            error = f"winws.exe завершился (код {self.winws.poll()})"
            self._log("ERROR", f"{strategy.name}: {error}")
            self._record_start_failure(strategy, error)
            self._set_status(STATUS_ERROR, f"«{strategy.name}» завершилась сразу после запуска")
            return

        report = probes.check_targets(
            self.root,
            self.config.settings.request_timeout,
            full=True,
            include_extra=self.config.settings.extra_services,
        )
        ok = report.ok(self.config.settings.min_success_rate)
        self._record(strategy, report, ok)
        self._publish_services(report)
        self._activate(strategy, report if ok else None)
        if ok:
            self._log("INFO", f"Вручную выбрана рабочая стратегия: {strategy.name}")
            self._notify("info", "Zapret Manager", f"Стратегия: {strategy.name}")
        else:
            self._set_status(
                STATUS_ERROR,
                f"«{strategy.name}» запущена, но проверка не пройдена ({report.summary()})",
            )
            self._log("WARN", f"Стратегия {strategy.name} запущена, но проверка не пройдена")

    def _job_reconnect(self) -> None:
        strategy = self.current or self._strategy_by_key(self.config.last_strategy)
        if strategy is None:
            self._job_benchmark(self.config.settings.quick_search, "переподключение")
            return
        self._log("INFO", f"Переподключение стратегии: {strategy.name}")
        self._set_status(STATUS_RECONNECTING, f"Перезапуск «{strategy.name}»")
        self.winws.kill_all("переподключение")
        if self._try_strategy(strategy, full=True):
            return
        self._log("WARN", "Переподключение не удалось — переключаюсь на другую стратегию")
        self._handle_failure("Не удалось переподключить текущую стратегию")

    def _job_stop(self) -> None:
        self._cancel.set()
        self._log("INFO", "Обход остановлен пользователем")
        self.winws.stop()
        self.current = None
        self.strategy_changed.emit("")
        self._retry_at = 0.0
        self._set_status(STATUS_STOPPED, "Обход остановлен вручную")

    # ----------------------------------------------------------------- updates
    def _updates_due(self, daily: bool = False) -> bool:
        raw = self.config.last_update_check
        if not raw:
            return True
        try:
            last = datetime.fromisoformat(raw)
        except ValueError:
            return True
        now = datetime.now()
        if daily:
            return last.date() < now.date()
        return now - last >= timedelta(days=1)

    def _hosts_sync_due(self) -> bool:
        raw = self.config.last_hosts_update
        if not raw:
            return True
        try:
            last = datetime.fromisoformat(raw)
        except ValueError:
            return True
        return datetime.now() - last >= timedelta(days=1)

    def _job_update_hosts(self, manual: bool) -> None:
        """Фоновое обновление hosts из Flowseal/zapret-discord-youtube."""
        if self._stop.is_set():
            return
        try:
            result = flowseal_hosts.sync(log=self._log)
        except Exception as exc:  # noqa: BLE001
            self._log("WARN", f"Hosts Telegram/Discord: не удалось обновить — {exc}")
            status: dict[str, object] = dict(flowseal_hosts.current_status())
            status.update(
                {
                    "error": str(exc),
                    "changed": False,
                    "at": self.config.last_hosts_update,
                }
            )
            self.hosts_sync_finished.emit(status)
            if manual:
                self._notify(
                    "warning",
                    "Zapret Manager",
                    f"Не удалось обновить hosts: {exc}",
                )
            return
        now = datetime.now().isoformat(timespec="seconds")
        self.config.last_hosts_update = now
        result["at"] = now
        self.hosts_sync_finished.emit(result)
        summary = (
            f"{result['entries']} записей: Telegram — {result['telegram']}, "
            f"Discord — {result['discord']}"
        )
        if result.get("changed"):
            self._log(
                "INFO",
                f"Hosts Telegram/Discord обновлён по Flowseal ({summary}), "
                "кэш DNS сброшен",
            )
        else:
            self._log("INFO", f"Hosts Telegram/Discord актуален ({summary})")
        if manual:
            self._notify(
                "info",
                "Zapret Manager",
                "Hosts обновлён: " + summary
                if result.get("changed")
                else "Hosts уже актуален: " + summary,
            )

    def _ipset_sync_due(self) -> bool:
        raw = self.config.last_ipset_update
        if not raw:
            return True
        try:
            last = datetime.fromisoformat(raw)
        except ValueError:
            return True
        return datetime.now() - last >= timedelta(days=1)

    def _job_update_ipset(self, manual: bool) -> None:
        """Фоновое обновление lists/ipset-all.txt из Flowseal .service/ipset-service.txt."""
        if self.root is None or self._stop.is_set():
            return
        try:
            result = ipset_sync.sync(self.root, timeout=20.0, log=self._log)
        except Exception as exc:  # noqa: BLE001
            self._log("WARN", f"IPSet: не удалось обновить — {exc}")
            status: dict[str, object] = dict(ipset_sync.current_status(self.root))
            status.update(
                {
                    "error": str(exc),
                    "changed": False,
                    "at": self.config.last_ipset_update,
                }
            )
            self.ipset_sync_finished.emit(status)
            if manual:
                self._notify(
                    "warning",
                    "Zapret Manager",
                    f"Не удалось обновить IPSet: {exc}",
                )
            return
        now = datetime.now().isoformat(timespec="seconds")
        self.config.last_ipset_update = now
        result["at"] = now
        self.ipset_sync_finished.emit(result)
        mode = str(result.get("mode") or "?")
        entries = int(result.get("entries") or 0)
        if result.get("changed"):
            self._log(
                "INFO",
                f"IPSet: список обновлён по Flowseal ({entries} подсетей), "
                f"режим сохранён: {mode}",
            )
            if mode == "loaded" and self.current is not None:
                self._log(
                    "INFO",
                    "IPSet: новые адреса применятся при следующем перезапуске стратегии",
                )
        else:
            self._log(
                "INFO",
                f"IPSet: список актуален ({entries} подсетей, режим {mode})",
            )
        if manual:
            mode_note = ""
            if mode == "none":
                mode_note = " (режим none — свежий список сохранён в ipset-all.txt.backup)"
            elif mode == "any":
                mode_note = " (режим any — свежий список сохранён в ipset-all.txt.backup)"
            self._notify(
                "info",
                "Zapret Manager",
                (
                    f"IPSet обновлён: {entries} подсетей{mode_note}"
                    if result.get("changed")
                    else f"IPSet уже актуален: {entries} подсетей{mode_note}"
                ),
            )

    def _update_loop(self) -> None:
        # Проверка после запуска, если с прошлой прошло больше суток.
        if self._updates_due():
            self._submit(
                "update-check", lambda: self._job_check_updates(False), dedupe=False
            )
            self._submit(
                "manager-check", lambda: self._job_check_manager(False), dedupe=False
            )
        while not self._stop.is_set():
            now = datetime.now()
            target = now.replace(hour=9, minute=0, second=0, microsecond=0)
            if target <= now:
                target += timedelta(days=1)
            while not self._stop.is_set():
                remaining = (target - datetime.now()).total_seconds()
                if remaining <= 0:
                    break
                self._stop.wait(min(remaining, 60.0))
            if self._stop.is_set():
                break
            # Ежедневная проверка в 9:00 по локальному времени.
            if self._updates_due(daily=True):
                self._submit(
                    "update-check", lambda: self._job_check_updates(False), dedupe=False
                )
                self._submit(
                    "manager-check", lambda: self._job_check_manager(False), dedupe=False
                )
            if self.config.settings.hosts_auto_update:
                self._submit(
                    "hosts-sync", lambda: self._job_update_hosts(False), dedupe=False
                )
            if self.config.settings.ipset_auto_update:
                self._submit(
                    "ipset-sync", lambda: self._job_update_ipset(False), dedupe=False
                )

    def _job_check_updates(self, manual: bool) -> None:
        if self.root is None:
            if manual:
                self._notify("warning", "Zapret Manager", "Папка zapret не найдена")
            return
        self._log("INFO", "Проверка обновлений zapret на GitHub…")
        try:
            release = updater.fetch_latest()
        except Exception as exc:  # noqa: BLE001
            self._log("WARN", f"Проверка обновлений не удалась: {exc}")
            if manual:
                self._notify(
                    "warning",
                    "Zapret Manager",
                    f"Не удалось проверить обновления: {exc}",
                )
            return

        local = self.zapret_version
        self.config.last_update_check = datetime.now().isoformat(timespec="seconds")
        if updater.is_newer(release.tag, local):
            self.latest_release = release
            self._log(
                "INFO",
                f"Доступно обновление zapret: {local or '—'} → {release.tag} "
                f"({release.page_url})",
            )
            self.update_available.emit(
                {"tag": release.tag, "local": local, "page_url": release.page_url}
            )
            self._notify(
                "info", "Zapret Manager", f"Доступно обновление zapret {release.tag}"
            )
            if self.config.settings.auto_update:
                status = self._refresh_activity()
                if status.get("protected"):
                    self._log(
                        "INFO",
                        "Автообновление zapret отложено: активна защита соединения ("
                        + activity.describe(status) + ")",
                    )
                else:
                    self._log("INFO", "Автообновление включено — устанавливаю без подтверждения")
                    self._job_install_update(release.tag)
            return

        self.latest_release = None
        self.update_available.emit(None)
        self._log(
            "INFO",
            f"Обновлений zapret нет: установлена {local or 'неизвестно'}, "
            f"на GitHub {release.tag}",
        )
        if manual:
            self._notify(
                "info",
                "Zapret Manager",
                f"Обновлений нет: zapret {release.tag} — последняя версия",
            )

    def _backup_config(self, tag: str) -> None:
        """Копирует config.json в backup перед обновлением zapret/менеджера."""
        try:
            backup_dir = paths.data_dir() / "backup"
            backup_dir.mkdir(parents=True, exist_ok=True)
            safe = re.sub(r"[^A-Za-z0-9._-]+", "_", tag).strip("_") or "update"
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            target = backup_dir / f"config-before-{safe}-{stamp}.json"
            if self.config.path.is_file():
                shutil.copy2(self.config.path, target)
                for stale in sorted(backup_dir.glob("config-before-*.json"))[:-10]:
                    try:
                        stale.unlink()
                    except OSError:
                        pass
                self._log("INFO", f"Сохранён бэкап config.json: {target.name}")
        except OSError as exc:
            self._log("WARN", f"Не удалось сохранить бэкап config.json: {exc}")

    def _job_install_update(
        self, tag: str | None = None, benchmark: bool = True
    ) -> bool:
        if self._update_in_progress:
            self._log("INFO", "Обновление уже выполняется — повторный запуск пропущен")
            return False
        self._update_in_progress = True
        try:
            return self._job_install_update_impl(tag, benchmark)
        finally:
            self._update_in_progress = False

    def _job_install_update_impl(
        self, tag: str | None = None, benchmark: bool = True
    ) -> bool:
        if self.root is None or self._stop.is_set():
            return False
        release = self.latest_release
        if release is None or (tag and release.tag != tag):
            try:
                release = updater.fetch_latest()
            except Exception as exc:  # noqa: BLE001
                self._log("ERROR", f"Обновление: {exc}")
                self._notify("error", "Zapret Manager", f"Обновление: {exc}")
                return False
        if not updater.is_newer(release.tag, self.zapret_version):
            self._log("INFO", f"Обновление не требуется: установлена {self.zapret_version}")
            return True

        self._backup_config(f"zapret-{release.tag}")
        self._cancel.clear()
        self._set_status(STATUS_TESTING, f"Обновление zapret до {release.tag}…")
        self._log("INFO", f"Обновление zapret до {release.tag}: останавливаю winws")
        self.winws.kill_all("обновление zapret")
        time.sleep(1.0)  # драйвер WinDivert отпускает файлы не мгновенно
        temp_dir = Path(tempfile.mkdtemp(prefix="zm-update-"))
        backup: Path | None = None
        try:
            archive = updater.download(
                release, temp_dir / f"zapret-{release.tag}.zip", self._log
            )
            source = updater.extract(archive, temp_dir / "src")
            backup, messages = updater.install_release(
                self.root, source, paths.data_dir() / "backup", self._log
            )
            for message in messages:
                self._log("INFO", message)
        except Exception as exc:  # noqa: BLE001
            self._log("ERROR", f"Обновление не установлено: {exc}")
            self._set_status(STATUS_ERROR, f"Обновление не установлено: {exc}")
            self._notify("error", "Zapret Manager", f"Обновление не установлено: {exc}")
            last = self._strategy_by_key(self.config.last_strategy)
            if last is not None:
                self._submit(
                    "restore-run",
                    lambda: self._job_switch(last.key),
                    dedupe=True,
                )
            return False
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

        self.config.zapret_version = release.tag
        self.latest_release = None
        self.update_available.emit(None)
        self.zapret_version_changed.emit(release.tag)
        self.current = None
        self._fail_streak = 0
        self.strategy_changed.emit("")
        self.rescan()
        self._prepare_lists()
        self._log("INFO", f"zapret обновлён до {release.tag}")
        self._notify("info", "Zapret Manager", f"zapret обновлён до {release.tag}")
        if benchmark:
            self._job_benchmark(
                self.config.settings.quick_search, f"обновление {release.tag}"
            )
            if (
                self._last_benchmark_ok is False
                and backup is not None
                and self.config.settings.auto_rollback
                and not self._stop.is_set()
                and not self._cancel.is_set()
            ):
                self._log(
                    "WARN",
                    "Новая версия zapret не дала рабочих стратегий — откатываю",
                )
                self._rollback_zapret(backup, "новая версия не работает")
                return False
        else:
            last = self._strategy_by_key(self.config.last_strategy)
            if last is not None:
                self._submit(
                    "apply-last",
                    lambda: self._job_switch(last.key),
                    dedupe=True,
                )
        return True

    def _job_check_manager(self, manual: bool) -> None:
        self._log("INFO", "Проверка обновлений Zapret Manager на GitHub…")
        try:
            release = selfupdate.fetch_latest()
        except Exception as exc:  # noqa: BLE001
            self._log("WARN", f"Обновление менеджера: {exc}")
            if manual:
                self._notify("warning", "Zapret Manager", f"Проверка не удалась: {exc}")
            return
        if not updater.is_newer(release.tag, APP_VERSION):
            self.manager_release = None
            self.manager_update_available.emit(None)
            self._log("INFO", f"Менеджер обновлён: {APP_VERSION} (на GitHub {release.tag})")
            if manual:
                self._notify(
                    "info",
                    "Zapret Manager",
                    f"Обновлений менеджера нет: {APP_VERSION}",
                )
            return
        self.manager_release = release
        self._log(
            "INFO",
            f"Доступно обновление менеджера: {APP_VERSION} → {release.tag}",
        )
        self.manager_update_available.emit(
            {"tag": release.tag, "page_url": release.page_url}
        )
        self._notify(
            "info",
            "Zapret Manager",
            f"Доступна новая версия менеджера: {release.tag}",
        )

    def _job_install_manager(self) -> None:
        if self._update_in_progress:
            self._log("INFO", "Обновление уже выполняется — повторный запуск пропущен")
            return
        self._update_in_progress = True
        try:
            self._job_install_manager_impl()
        finally:
            self._update_in_progress = False

    def _job_install_manager_impl(self) -> None:
        release = self.manager_release
        if release is None:
            try:
                release = selfupdate.fetch_latest()
            except Exception as exc:  # noqa: BLE001
                self._log("ERROR", f"Обновление менеджера: {exc}")
                return
        if not updater.is_newer(release.tag, APP_VERSION):
            self._log("INFO", "Обновление менеджера не требуется")
            return
        if not selfupdate.can_update():
            self._log(
                "WARN",
                "Самообновление доступно только для установленного exe, не из исходников",
            )
            self._notify(
                "warning",
                "Zapret Manager",
                "Самообновление работает только для установленного exe",
            )
            return
        self._backup_config(f"manager-{release.tag}")
        destination = (
            paths.data_dir() / "updates" / f"ZapretManager-{release.tag}.exe"
        )
        self._set_status(STATUS_TESTING, f"Обновление менеджера до {release.tag}…")
        try:
            selfupdate.download(release, destination, self._log)
            selfupdate.launch_update(destination, selfupdate.target_executable())
        except Exception as exc:  # noqa: BLE001
            self._log("ERROR", f"Не удалось скачать менеджер: {exc}")
            self._set_status(STATUS_ERROR, f"Обновление менеджера: {exc}")
            self._notify("error", "Zapret Manager", f"Обновление не удалось: {exc}")
            return
        self._log("INFO", "Перезапуск для установки новой версии менеджера…")
        self.quit_requested.emit()

    # ---------------------------------------------------------------- watchdog
    def _check_gearup_drivers(self) -> None:
        """Отслеживает появление сетевых драйверов GearUP и предупреждает о них."""
        try:
            drivers = gearup.network_drivers()
        except Exception:  # noqa: BLE001
            return
        names = tuple(sorted({str(item.get("name") or "") for item in drivers}))
        names = tuple(name for name in names if name)
        if self._gearup_drivers_seen is None:
            self._gearup_drivers_seen = names
            return
        new = [name for name in names if name not in self._gearup_drivers_seen]
        gone = [name for name in self._gearup_drivers_seen if name not in names]
        if not new and not gone:
            return
        self._gearup_drivers_seen = names
        if new:
            self._log(
                "WARN",
                "GearUP: обнаружены сетевые драйверы ("
                + ", ".join(new)
                + ") — возможен конфликт с zapret; watchdog переподберёт стратегию при сбоях",
            )
            self._notify(
                "warning",
                "Zapret Manager",
                "GearUP установил сетевые драйверы: "
                + ", ".join(new)
                + ". Возможен конфликт с обходом — следите за статусом.",
            )
        if gone:
            self._log(
                "INFO",
                "GearUP: сетевые драйверы сняты/удалены: " + ", ".join(gone),
            )
        self.gearup_drivers_changed.emit(list(drivers))

    def _yield_to_rust(self) -> None:
        """Корректно передаёт управление Zapret Manager RS и завершает Python-версию."""
        if self._rust_yield_started:
            return
        self._rust_yield_started = True
        self._log(
            "WARN",
            "Обнаружен Zapret Manager RS — останавливаю Python-версию и передаю управление "
            "(winws, QUIC и PAC/прокси будут сняты)",
        )
        self._notify(
            "info",
            "Zapret Manager",
            "Запущен Zapret Manager RS — Python-версия передаёт управление и закрывается",
        )
        try:
            self._cancel.set()
            self.winws.kill_all("передача управления Zapret Manager RS")
            quic_block.apply(False, None)
            youtube_proxy.deactivate(None)
        except Exception as exc:  # noqa: BLE001
            self._log("WARN", f"Передача управления: ошибка очистки — {exc}")
        try:
            self.youtube_proxy_status = youtube_proxy.status()
            self.youtube_proxy_changed.emit(self.youtube_proxy_status)
        except Exception:  # noqa: BLE001
            pass
        try:
            self._set_status(STATUS_STOPPED, "Управление передано Zapret Manager RS")
        except Exception:  # noqa: BLE001
            pass
        self.quit_requested.emit()

    def _reset_after_environment(self, reason: str) -> None:
        """Сброс кэшей и счётчиков после сна/смены сети; пауза на инициализацию."""
        probes.reset_base_cache()
        youtube._invalidate()
        network.current_network_key(force=True)
        self._service_fail_counts.clear()
        self._confirm_at = 0.0
        self._retry_at = 0.0
        self._last_full_check = 0.0
        self._fail_streak = 0
        self._resume_grace_until = time.monotonic() + 8.0
        self._last_watchdog_tick = 0.0
        self._log(
            "INFO",
            f"Системное событие: {reason}. Жду инициализацию сети 8 с, затем проверка.",
        )

    def _watchdog_loop(self) -> None:
        while not self._stop.wait(2.0):
            if self._stop.is_set():
                break
            if not self._rust_yield_started and conflicts.rust_manager_pids():
                self._yield_to_rust()
                break
            now = time.monotonic()
            # Выход из сна/гибернации: разрыв в монотонном времени > 10 с.
            if now - self._last_mono_tick > 10.0:
                self._reset_after_environment("пробуждение после сна/гибернации")
            self._last_mono_tick = now
            if now - self._last_net_check >= 30.0:
                self._last_net_check = now
                key = network.current_network_key()
                if self._last_net_key is None:
                    self._last_net_key = key
                elif key != self._last_net_key and key != "unknown":
                    self._last_net_key = key
                    self._reset_after_environment("изменилось сетевое подключение")
            driver_now = now
            if driver_now - self._last_gearup_driver_check >= 10:
                self._last_gearup_driver_check = driver_now
                self._check_gearup_drivers()
            if (
                self.config.settings.youtube_proxy_enabled
                and now - self._last_youtube_proxy_check >= 60
            ):
                self._last_youtube_proxy_check = now
                self._submit("youtube-proxy-check", self._job_check_youtube_proxy)
            if self.root is None or not self.strategies:
                continue
            settings = self.config.settings
            if not settings.watchdog_enabled:
                continue
            if self.status in (STATUS_STOPPED, STATUS_TESTING, STATUS_STARTING):
                continue
            if now < self._resume_grace_until:
                continue
            # Подтверждение сбоя быстрой повторной проверкой (5–10 с).
            if self._confirm_at and now >= self._confirm_at:
                self._confirm_at = 0.0
                self._submit("confirm-check", self._job_watchdog, dedupe=True)
                continue
            # Адаптивный интервал: при подозрении на сбой — чаще.
            interval = float(settings.check_interval)
            if any(self._service_fail_counts.values()):
                interval = max(8.0, min(interval, 15.0))
            if now - self._last_watchdog_tick < interval:
                continue
            self._last_watchdog_tick = now
            self._submit("watchdog", self._job_watchdog)

    def _job_watchdog(self) -> None:
        if self._stop.is_set():
            return
        now = time.monotonic()
        if now < self._resume_grace_until:
            return
        if now - self._last_conflict_check > 300:
            self._job_check_conflicts()
        if now - self._last_game_check > 300:
            self._job_check_game_server()
        if now - self._last_site_check > 600:
            self._job_check_sites()
        if now - self._last_log_prune > 6 * 3600:
            self._prune_winws_logs()
        settings = self.config.settings
        if not settings.watchdog_enabled:
            return
        if self.status == STATUS_STOPPED:
            return

        if self._retry_at:
            if now < self._retry_at:
                return
            self._retry_at = 0.0
            if self._deferred_recovery or any(self._service_fail_counts.values()):
                self._deferred_recovery = False
                self._trigger_recovery(["discord/youtube"])
            else:
                self._log("INFO", "Повторная попытка подбора стратегии")
                self._job_benchmark(False, "повтор после сбоя")
            return

        if not probes.base_internet_ok():
            if self.status != STATUS_NO_INTERNET:
                self._log("WARN", "Базовый интернет недоступен — обход не трогаю")
                self._set_status(
                    STATUS_NO_INTERNET,
                    "Нет доступа к интернету. Проверьте Wi-Fi/кабель.",
                )
            self._fail_streak = 0
            self._service_fail_counts.clear()
            self._confirm_at = 0.0
            return
        if self.status == STATUS_NO_INTERNET:
            self._log("INFO", "Базовый интернет восстановился — жду инициализацию сети")
            self._resume_grace_until = time.monotonic() + 5.0
            self._set_status(STATUS_RECONNECTING, "Сеть восстановилась, проверяю…")
            return

        if self.current is None:
            self._log("INFO", "Нет активной стратегии — запускаю подбор")
            self._job_benchmark(settings.quick_search, "нет активной стратегии")
            return

        if not self._check_running():
            self._log("WARN", "winws.exe не запущен — перезапускаю стратегию")
            self._set_status(STATUS_RECONNECTING, "Процесс обхода завершился")
            self._handle_failure("winws.exe неожиданно завершился", emergency=True)
            return

        full = (
            self._last_full_check <= 0
            or now - self._last_full_check >= settings.extended_check_interval
        )
        if full:
            self._last_full_check = now
        report = probes.check_targets(
            self.root,
            settings.request_timeout,
            full=full,
            include_extra=full and settings.extra_services,
        )
        self._last_report = report
        if report.avg_ms is not None:
            self._last_avg_ms = report.avg_ms
        self._watchdog_round += 1
        if full:
            self._log("DEBUG", f"Плановая полная проверка: {report.summary()}")

        recovered = self._process_service_health(report)
        self._update_diag_from_report(report)
        if recovered:
            # _process_service_health уже запустил восстановление или отложил его.
            return

        states = self._service_states()
        core_problem = False
        for service in ("discord", "youtube"):
            comps = (states.get(service) or {}).get("components") or {}
            if any(c.get("state") == health.HealthState.FAILED.value for c in comps.values()):
                core_problem = True
        pending = sum(self._service_fail_counts.values())
        if report.ok(settings.min_success_rate) or (not core_problem and pending == 0):
            if self._fail_streak:
                self._log("INFO", "Соединение восстановилось")
            self._fail_streak = 0
            if status := self._refresh_activity():
                self._activity_status = status
            note = ""
            if core_problem:
                note = " · сбои подтверждаются"
            self._set_status(
                STATUS_ACTIVE,
                f"Обход работает · {report.summary()}{self._service_note(report)}{note}",
            )
            self._emit_diagnostics()
            return

        # Есть подтверждённые/подозреваемые сбои, но порог ещё не достигнут:
        # не рвём рабочее соединение, только отражаем состояние.
        if pending:
            self._set_status(
                STATUS_ACTIVE,
                f"Обход работает, есть сбои ({pending}/{settings.fail_threshold}) · "
                f"{report.summary()}",
            )
        else:
            self._set_status(
                STATUS_ACTIVE,
                f"Обход работает · {report.summary()}{self._service_note(report)}",
            )
        self._emit_diagnostics()

    def _handle_failure(self, reason: str, emergency: bool = False) -> None:
        if self._stop.is_set():
            return
        settings = self.config.settings
        if self._recovery_in_progress and not emergency:
            self._log("DEBUG", "Восстановление уже выполняется — повторный запуск пропущен")
            return
        status = self._refresh_activity()
        if not emergency and status.get("protected") and self._check_running():
            self._deferred_recovery = True
            self._log(
                "WARN",
                f"Сбой ({reason}), но активна защита соединения ({activity.describe(status)}) — "
                "переключение отложено",
            )
            return
        now = time.monotonic()
        if not emergency:
            interval = settings.min_switch_interval * (2 ** min(self._switch_backoff, 3))
            elapsed = now - self._last_switch_at
            if elapsed < interval:
                wait = int(interval - elapsed)
                self._log(
                    "WARN",
                    f"Переключение отложено на {wait} с (cooldown/backoff {interval} с): "
                    "недавно уже меняли стратегию",
                )
                self._retry_at = now + wait
                self._deferred_recovery = True
                return
        self._recovery_in_progress = True
        self._deferred_recovery = False
        self._reconnect_count += 1
        self._last_failure_reason = reason
        self._switch_backoff = min(3, self._switch_backoff + 1)
        self._service_fail_counts.clear()
        try:
            self._log("WARN", f"Сбой обхода: {reason}")
            self._set_status(STATUS_RECONNECTING, "Ищу лучшую рабочую стратегию…")

            current = self.current
            if current is not None:
                self.config.record_disconnect(current.key, reason[:400])
                self._log(
                    "WARN",
                    f"Стратегия «{current.name}» исключена из рейтинга до следующей удачной проверки",
                )
                self.ratings_changed.emit(self.ratings_view())

            self.winws.kill_all("сбой соединения")

            current_key = current.key if current else None
            ranked: list[tuple[Strategy, float]] = []
            for key, entry in self.config.working_ranked():
                strategy = self._strategy_by_key(key)
                if strategy is None or strategy.key == current_key:
                    continue
                ranked.append((strategy, float(entry.get("score") or 0)))

            for strategy, score in ranked:
                if self._stop.is_set():
                    return
                self._log(
                    "INFO",
                    f"Пробую лучшую сохранённую стратегию: {strategy.name} "
                    f"(оценка {int(round(score))})",
                )
                if self._try_strategy(strategy, full=True):
                    self._notify(
                        "warning",
                        "Zapret Manager",
                        f"Обход восстановлен на стратегии «{strategy.name}»",
                    )
                    return

            if ranked:
                self._log("WARN", "Сохранённые стратегии не отвечают — полный перебор")
            else:
                self._log("INFO", "Сохранённых резервных стратегий нет — полный перебор")
            self._job_benchmark(False, "после сбоя")
        finally:
            self._recovery_in_progress = False

    def _update_diag_from_report(self, report: probes.Report) -> None:
        self._diag_latest.update(
            {
                "at": datetime.now().isoformat(timespec="seconds"),
                "services": self._service_states(),
                "last_check_summary": report.summary(),
                "avg_ms": report.avg_ms if report.avg_ms is not None else self._last_avg_ms,
                "base_ok": report.base_ok,
            }
        )

    def _emit_diagnostics(self) -> None:
        if self._diag_latest:
            self.diagnostics_updated.emit(dict(self._diag_latest))

    def diag_snapshot(self) -> dict[str, Any]:
        return dict(self._diag_latest)

    def run_diagnostics(self, mode: str = "full") -> None:
        self._submit(
            f"diagnostics-{mode}",
            lambda: self._job_diagnostics(mode),
            dedupe=True,
        )

    def check_discord(self) -> None:
        self.run_diagnostics("discord")

    def check_youtube(self) -> None:
        self.run_diagnostics("youtube")

    def restore_working_configuration(self) -> None:
        self._submit("restore-working", self._job_restore_working, dedupe=True)

    def _job_restore_working(self) -> None:
        if self._stop.is_set():
            return
        key = self.config.last_strategy
        strategy = self._strategy_by_key(key) if key else None
        if strategy is None:
            self._log("WARN", "Нет сохранённой рабочей конфигурации для возврата")
            self._notify("warning", "Zapret Manager", "Нет сохранённой рабочей конфигурации")
            return
        self._log("INFO", f"Возврат к последней рабочей конфигурации: {strategy.name}")
        self._cancel.clear()
        self._job_switch(strategy.key)

    def _job_diagnostics(self, mode: str) -> None:
        if self._stop.is_set():
            return
        settings = self.config.settings
        timeout = min(10.0, max(3.0, settings.request_timeout))
        snapshot: dict[str, Any] = dict(self._diag_latest)
        snapshot["checking"] = True
        self.diagnostics_updated.emit(dict(snapshot))
        if mode in ("full", "youtube") and self.root is not None:
            report = probes.check_targets(
                self.root,
                timeout,
                full=True,
                include_extra=settings.extra_services,
            )
            self._last_report = report
            self._ingest_report(report)
            snapshot["last_check_summary"] = report.summary()
            if report.avg_ms is not None:
                self._last_avg_ms = report.avg_ms
        elif mode == "quick":
            report = probes.check_targets(
                self.root, timeout, full=False, include_extra=False
            )
            self._ingest_report(report)
            snapshot["last_check_summary"] = report.summary()
        if mode in ("full", "discord"):
            snapshot["discord_diag"] = discord_diag.check_discord(
                timeout, deep=(mode == "full")
            )
        if mode in ("full", "youtube"):
            snapshot["youtube_diag"] = youtube.diagnose(
                timeout, deep=(mode == "full")
            )
        if mode == "full":
            snapshot["route"] = youtube_proxy.diagnose(timeout)
            snapshot["dns"] = dns_check.check(timeout)
            self._last_dns_results = list(snapshot["dns"])
        elif "dns" not in snapshot and self._last_dns_results:
            snapshot["dns"] = list(self._last_dns_results)
        snapshot["services"] = self._service_states()
        snapshot["activity"] = self._refresh_activity()
        snapshot["network"] = network.current_network_key()
        snapshot["uptime_s"] = int(time.monotonic() - self._started_mono)
        snapshot["strategy"] = self.current.name if self.current else ""
        snapshot["reconnects"] = self._reconnect_count
        snapshot["last_failure"] = self._last_failure_reason
        snapshot["last_success_at"] = self._last_success_at
        snapshot["avg_ms"] = self._last_avg_ms
        snapshot["process"] = network.process_stats()
        snapshot["base_ok"] = probes.base_internet_ok()
        snapshot["winws_pid"] = self.winws.pid
        snapshot["winws_running"] = self._check_running()
        snapshot["usque"] = youtube_proxy.status()
        snapshot["at"] = datetime.now().isoformat(timespec="seconds")
        snapshot["checking"] = False
        self._diag_latest = snapshot
        self.diagnostics_updated.emit(dict(snapshot))
        if mode in ("full", "discord", "youtube"):
            self._log(
                "INFO",
                f"Диагностика ({mode}): Discord — "
                f"{str((snapshot.get('discord_diag') or {}).get('state') or '—')}, "
                f"YouTube — {str((snapshot.get('youtube_diag') or {}).get('state') or '—')}, "
                f"сводка: {snapshot.get('last_check_summary') or '—'}",
            )

    # ------------------------------------------------------------------ helper
    def dump_status(self) -> dict[str, Any]:
        return {
            "root": str(self.root) if self.root else None,
            "status": self.status,
            "detail": self.status_detail,
            "current": self.current_name,
            "strategies": len(self.strategies),
            "fail_streak": self._fail_streak,
            "time": datetime.now().isoformat(timespec="seconds"),
        }
