"""Главное окно: статус, таблица стратегий, логи и настройки."""

from __future__ import annotations

import html
import csv
import re
from datetime import datetime
from pathlib import Path

from PyQt6.QtCore import QEasingCurve, QPropertyAnimation, Qt, QUrl
from PyQt6.QtGui import QColor, QDesktopServices, QFont, QIcon
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGraphicsOpacityEffect,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from core import bcu, discord, flowseal_hosts, gearup, ipset_sync, netch, paths, telegram, updater
from core.applog import directory_size
from core.controller import (
    STATUS_ACTIVE,
    STATUS_ERROR,
    STATUS_LABELS,
    STATUS_NO_INTERNET,
    Controller,
)
from core.version import APP_NAME, APP_VERSION
from . import brand_icons, icons
from .details import StrategyDetailsDialog
from .theme import apply_theme
from .toggle import ToggleSwitch

LOG_COLORS = {
    "ERROR": "#f87171",
    "WARN": "#fbbf24",
    "DEBUG": "#94a3b8",
    "INFO": "#e2e8f0",
}


class _NumericItem(QTableWidgetItem):
    def __init__(self, text: str, value: float) -> None:
        super().__init__(text)
        self._value = value

    def __lt__(self, other: QTableWidgetItem) -> bool:
        if isinstance(other, _NumericItem):
            return self._value < other._value
        return super().__lt__(other)


class MainWindow(QMainWindow):
    def __init__(self, controller: Controller, tray_icon: QIcon) -> None:
        super().__init__()
        self.controller = controller
        self._allow_close = False
        self._tray_hint_shown = False
        app = QApplication.instance()
        self._base_style = app.styleSheet() if app is not None else ""
        self._log_lines: list[tuple[str, str]] = []
        self._zapret_update: str | None = None
        self._manager_update: str | None = None

        self.setWindowTitle(f"{APP_NAME} {APP_VERSION} Stable Beta — обход DPI")
        self.setWindowIcon(tray_icon)
        self.resize(980, 690)
        self.setMinimumSize(960, 620)

        self._build_ui()
        self._connect_signals()
        self._load_settings()
        self._update_root_label()
        self._update_status(controller.status, controller.status_detail)
        self._update_strategy(controller.current_name)
        self._refresh_table()
        self._on_diagnostics_updated(self.controller.diag_snapshot())

    # -------------------------------------------------------------------- ui
    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root_layout = QVBoxLayout(central)
        root_layout.setContentsMargins(16, 14, 16, 10)
        root_layout.setSpacing(10)

        header = QHBoxLayout()
        header.setSpacing(8)
        title = QLabel(f"{APP_NAME} {APP_VERSION} · Stable Beta")
        title.setObjectName("appTitle")
        subtitle = QLabel("обход DPI")
        subtitle.setObjectName("footer")
        header.addWidget(title)
        header.addWidget(subtitle)
        header.addStretch(1)
        self.sites_button = QToolButton()
        self.sites_button.setObjectName("sitesButton")
        self.sites_button.setText("Мои адреса")
        self.sites_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.sites_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.sites_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.sites_button.setToolTip(
            "Мои адреса: сервер и сайты, которым нужен обход zapret. "
            "При добавлении ссылка приводится к домену и попадает в список "
            "обхода zapret."
        )
        self.sites_menu = QMenu(self.sites_button)
        self.sites_menu.setToolTipsVisible(True)
        self.sites_button.setMenu(self.sites_menu)
        header.addWidget(self.sites_button)
        self.menu_button = QPushButton("☰")
        self.menu_button.setObjectName("menuButton")
        self.menu_button.setFixedSize(40, 40)
        self.menu_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.menu_button.setToolTip("Меню: стратегии, настройки, логи")
        self.menu_button.setStyleSheet(
            "QPushButton#menuButton {"
            "background:#1d4ed8; color:#ffffff; border:none;"
            "border-radius:20px; font-size:20px; font-weight:700; padding:0;"
            "}"
            "QPushButton#menuButton:hover { background:#1e40af; }"
            "QPushButton#menuButton:pressed { background:#1e3a8a; }"
        )
        self.menu_button.clicked.connect(self._show_menu)
        header.addWidget(self.menu_button)
        root_layout.addLayout(header)

        content = QHBoxLayout()
        content.setSpacing(12)

        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(330)
        self.sidebar = sidebar
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(12, 12, 12, 12)
        side.setSpacing(12)

        card = QFrame()
        card.setObjectName("statusCard")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(14, 12, 14, 12)
        card_layout.setSpacing(5)

        status_top = QHBoxLayout()
        status_top.setSpacing(10)
        self.status_dot = QLabel()
        self.status_dot.setFixedSize(20, 20)
        self.status_label = QLabel("Остановлено")
        self.status_label.setObjectName("statusTitle")
        self.status_label.setWordWrap(True)
        status_top.addWidget(self.status_dot)
        status_top.addWidget(self.status_label, 1)
        card_layout.addLayout(status_top)

        self.detail_label = QLabel("Приложение запущено")
        self.detail_label.setObjectName("statusDetail")
        self.detail_label.setWordWrap(True)
        card_layout.addWidget(self.detail_label)

        card_layout.addSpacing(4)
        caption = QLabel("ТЕКУЩАЯ СТРАТЕГИЯ")
        caption.setObjectName("caption")
        card_layout.addWidget(caption)
        self.strategy_label = QLabel("—")
        self.strategy_label.setObjectName("strategyName")
        self.strategy_label.setWordWrap(True)
        card_layout.addWidget(self.strategy_label)
        side.addWidget(card)

        services_box = QGroupBox("Сервисы")
        services_layout = QVBoxLayout(services_box)
        services_layout.setContentsMargins(10, 12, 10, 10)
        services_layout.setSpacing(6)
        self.service_labels: dict[str, QLabel] = {}
        self._service_titles = {
            "discord": "Discord",
            "youtube": "YouTube",
            "telegram": "Telegram",
            "whatsapp": "WhatsApp",
            "instagram": "Instagram",
        }
        services_row = QHBoxLayout()
        services_row.setSpacing(6)
        for key, title_text in self._service_titles.items():
            pill = QLabel()
            pill.setObjectName("servicePill")
            pill.setFixedSize(46, 46)
            pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
            pill.setAccessibleName(title_text)
            pill.setToolTip(f"{title_text}: нет данных")
            pill.setStyleSheet(
                "background:#f8fafc; border:3px solid #cbd5e1;"
                "border-radius:23px;"
            )
            pill.setPixmap(brand_icons.service_pixmap(key, 26))
            self.service_labels[key] = pill
            services_row.addWidget(pill)
        services_layout.addLayout(services_row)
        side.addWidget(services_box)

        programs_box = QGroupBox("Дополнительные программы")
        programs_layout = QVBoxLayout(programs_box)
        programs_layout.setContentsMargins(10, 12, 10, 10)
        programs_layout.setSpacing(8)
        # Discord — первым, выше BCU.
        self.discord_status_label = QLabel("Проверка…")
        self.discord_status_label.setObjectName("footer")
        self.discord_status_label.setWordWrap(True)
        programs_layout.addWidget(self.discord_status_label)
        self.discord_button = QPushButton("Установить Discord")
        self.discord_button.setObjectName("primary")
        self.discord_button.setToolTip(
            "Официальный клиент Discord — установка в один клик"
        )
        programs_layout.addWidget(self.discord_button)
        self.discord_progress = QProgressBar()
        self.discord_progress.setFixedHeight(14)
        self.discord_progress.setTextVisible(True)
        self.discord_progress.setRange(0, 100)
        self.discord_progress.hide()
        programs_layout.addWidget(self.discord_progress)
        self.discord_cancel_button = QPushButton("Отменить скачивание")
        self.discord_cancel_button.hide()
        programs_layout.addWidget(self.discord_cancel_button)
        discord_separator = QFrame()
        discord_separator.setFrameShape(QFrame.Shape.HLine)
        discord_separator.setFrameShadow(QFrame.Shadow.Sunken)
        programs_layout.addWidget(discord_separator)
        self.bcu_status_label = QLabel("Проверка…")
        self.bcu_status_label.setObjectName("footer")
        self.bcu_status_label.setWordWrap(True)
        programs_layout.addWidget(self.bcu_status_label)
        self.bcu_button = QPushButton("Скачать BCU")
        self.bcu_button.setObjectName("primary")
        self.bcu_button.setToolTip(
            "Bulk Crap Uninstaller — пакетное удаление программ"
        )
        programs_layout.addWidget(self.bcu_button)
        bcu_actions = QHBoxLayout()
        bcu_actions.setSpacing(6)
        self.bcu_update_button = QPushButton("Обновить")
        self.bcu_update_button.hide()
        self.bcu_remove_button = QPushButton("Удалить")
        self.bcu_remove_button.hide()
        bcu_actions.addWidget(self.bcu_update_button)
        bcu_actions.addWidget(self.bcu_remove_button)
        bcu_actions.addStretch(1)
        programs_layout.addLayout(bcu_actions)
        self.bcu_progress = QProgressBar()
        self.bcu_progress.setFixedHeight(14)
        self.bcu_progress.setTextVisible(True)
        self.bcu_progress.setRange(0, 100)
        self.bcu_progress.hide()
        programs_layout.addWidget(self.bcu_progress)
        self.bcu_cancel_button = QPushButton("Отменить скачивание")
        self.bcu_cancel_button.hide()
        programs_layout.addWidget(self.bcu_cancel_button)
        self.addon_catalog_button = QPushButton("Каталог дополнений…")
        programs_layout.addWidget(self.addon_catalog_button)
        self.booster_button = QPushButton("Дополнения (GearUP / Netch / BCU)…")
        self.booster_button.setToolTip(
            "Дополнительные утилиты: GearUP Booster, Netch, BCU и каталог дополнений"
        )
        programs_layout.addWidget(self.booster_button)
        side.addWidget(programs_box)
        youtube_proxy_box = QGroupBox("YouTube через WARP (usque)")
        youtube_proxy_layout = QVBoxLayout(youtube_proxy_box)
        youtube_proxy_layout.setContentsMargins(10, 12, 10, 10)
        youtube_proxy_layout.setSpacing(8)
        self.youtube_proxy_status = QLabel("Проверка…")
        self.youtube_proxy_status.setObjectName("footer")
        self.youtube_proxy_status.setWordWrap(True)
        youtube_proxy_layout.addWidget(self.youtube_proxy_status)
        self.youtube_proxy_check = QCheckBox("YouTube через WARP (резерв)")
        self.youtube_proxy_check.setToolTip(
            "Встроенный открытый клиент usque (MIT): только YouTube-домены идут "
            "через бесплатный Cloudflare WARP (локальный SOCKS5), остальное — "
            "напрямую. При первом включении регистрируется WARP-профиль. "
            "Бесплатный WARP обычно тянет до 720p."
        )
        youtube_proxy_layout.addWidget(self.youtube_proxy_check)
        side.addWidget(youtube_proxy_box)
        side.addStretch(1)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(8)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_strategies_tab(), "Стратегии")
        self.tabs.addTab(self._build_logs_tab(), "Логи")
        self.tabs.addTab(self._build_settings_tab(), "Настройки")
        self.tabs.addTab(self._build_booster_tab(), "Дополнения")
        self.tabs.addTab(self._build_diagnostics_tab(), "Диагностика")
        self.tabs.tabBar().hide()
        self.tabs.currentChanged.connect(self._on_tab_changed)
        self._tab_anim: QPropertyAnimation | None = None
        self._tab_effect: QGraphicsOpacityEffect | None = None
        right_layout.addWidget(self.tabs, 1)

        footer_row = QHBoxLayout()
        footer_row.setSpacing(10)
        footer = QLabel(
            "Приложение работает в системном трее. Закрытие окна не останавливает обход."
        )
        footer.setObjectName("footer")
        footer.setWordWrap(True)
        footer_row.addWidget(footer, 1)
        self.update_button = QPushButton("Обновить")
        self.update_button.setObjectName("updateButton")
        self.update_button.setToolTip(
            "Проверить и установить обновления zapret и Zapret Manager"
        )
        self.update_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.update_button.clicked.connect(self.controller.update_all)
        self._style_update_button(False)
        footer_row.addWidget(self.update_button, 0, Qt.AlignmentFlag.AlignRight)
        right_layout.addLayout(footer_row)

        content.addWidget(sidebar)
        content.addWidget(right, 1)
        root_layout.addLayout(content, 1)
        self._refresh_youtube_proxy(self.controller.youtube_proxy_status)
        self._refresh_discord()
        self._refresh_bcu()
        self._refresh_gearup()
        self._refresh_netch()
        self._refresh_hosts_status()
        self._refresh_ipset_status()
        self._refresh_sites_menu()

    def _build_diagnostics_tab(self) -> QWidget:
        content = QWidget()
        outer = QVBoxLayout(content)
        outer.setContentsMargins(10, 10, 10, 10)
        outer.setSpacing(10)
        intro = QLabel(
            "Реальные измерения: Discord API/Gateway WebSocket/CDN, YouTube (страница, превью, "
            "видеосерверы, ссылка yt-dlp, медиаданные), DNS, маршрут WARP/прямой, "
            "состояние процессов и ресурсы. Голосовой канал Discord без клиента — UNKNOWN."
        )
        intro.setWordWrap(True)
        outer.addWidget(intro)

        buttons = QHBoxLayout()
        buttons.setSpacing(6)
        self.diag_quick_button = QPushButton("Быстрая проверка")
        self.diag_full_button = QPushButton("Полная диагностика")
        self.diag_full_button.setObjectName("primary")
        self.diag_discord_button = QPushButton("Проверить Discord")
        self.diag_youtube_button = QPushButton("Проверить YouTube")
        for button in (
            self.diag_quick_button,
            self.diag_full_button,
            self.diag_discord_button,
            self.diag_youtube_button,
        ):
            buttons.addWidget(button)
        buttons.addStretch(1)
        outer.addLayout(buttons)

        buttons2 = QHBoxLayout()
        buttons2.setSpacing(6)
        self.diag_reconnect_button = QPushButton("Восстановить соединение")
        self.diag_restore_button = QPushButton("Вернуть рабочую конфигурацию")
        self.diag_export_button = QPushButton("Экспорт диагностики")
        for button in (
            self.diag_reconnect_button,
            self.diag_restore_button,
            self.diag_export_button,
        ):
            buttons2.addWidget(button)
        buttons2.addStretch(1)
        outer.addLayout(buttons2)

        def make_box(title: str) -> tuple[QGroupBox, QLabel]:
            box = QGroupBox(title)
            layout = QVBoxLayout(box)
            layout.setContentsMargins(12, 12, 12, 12)
            label = QLabel("Нет данных — нажмите кнопку проверки.")
            label.setObjectName("footer")
            label.setWordWrap(True)
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            layout.addWidget(label)
            outer.addWidget(box)
            return box, label

        self.diag_summary_box, self.diag_summary_label = make_box("Сводка")
        self.diag_services_box, self.diag_services_label = make_box("Сервисы и компоненты")
        self.diag_discord_box, self.diag_discord_label = make_box("Discord")
        self.diag_youtube_box, self.diag_youtube_label = make_box("YouTube и видеопоток")
        self.diag_dns_box, self.diag_dns_label = make_box("DNS")
        self.diag_route_box, self.diag_route_label = make_box("Маршрут и прокси")
        self.diag_process_box, self.diag_process_label = make_box("Процессы и ресурсы")
        outer.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(content)
        return scroll

    def _on_tab_changed(self, index: int) -> None:
        self._update_menu_state()
        self._animate_tab(index)

    def _animate_tab(self, index: int) -> None:
        if not self.isVisible() or self.windowState() & Qt.WindowState.WindowMinimized:
            return
        widget = self.tabs.widget(index)
        if widget is None:
            return
        try:
            effect = QGraphicsOpacityEffect(widget)
            widget.setGraphicsEffect(effect)
            animation = QPropertyAnimation(effect, b"opacity", widget)
            animation.setDuration(180)
            animation.setStartValue(0.0)
            animation.setEndValue(1.0)
            animation.setEasingCurve(QEasingCurve.Type.InOutCubic)
            animation.finished.connect(lambda w=widget: w.setGraphicsEffect(None))
            self._tab_effect = effect
            self._tab_anim = animation
            animation.start()
        except Exception:  # noqa: BLE001
            pass

    def _on_diagnostics_updated(self, data: object) -> None:
        if not hasattr(self, "diag_summary_label"):
            return
        if not isinstance(data, dict) or not data:
            self.diag_summary_label.setText("Нет данных — нажмите кнопку проверки.")
            return
        if data.get("checking"):
            self.diag_summary_label.setText("Выполняется проверка…")
            return
        labels = {
            "healthy": "HEALTHY", "degraded": "DEGRADED", "failed": "FAILED",
            "unknown": "UNKNOWN", "checking": "CHECKING",
        }
        def st(value: object) -> str:
            key = str(value or "unknown")
            return labels.get(key, key)
        uptime = int(data.get("uptime_s") or 0)
        hours, rem = divmod(uptime, 3600)
        minutes, seconds = divmod(rem, 60)
        summary_lines = [
            f"Время: {data.get('at') or '—'}",
            f"Стратегия: {data.get('strategy') or '—'}",
            f"Аптайм: {hours} ч {minutes} мин {seconds} с · переподключений: {data.get('reconnects', 0)}",
            f"Последняя успешная проверка: {data.get('last_success_at') or '—'}",
            f"Последняя причина сбоя: {data.get('last_failure') or '—'}",
            f"Средняя задержка: {data.get('avg_ms') if data.get('avg_ms') is not None else '—'} мс · "
            f"базовый интернет: {'есть' if data.get('base_ok') else 'НЕТ'}",
            f"Проверка: {data.get('last_check_summary') or '—'}",
            f"Защита соединения: {self._diag_activity_text(data.get('activity'))}",
        ]
        self.diag_summary_label.setText("\n".join(summary_lines))

        services = data.get("services") or {}
        svc_lines = []
        for name, info in services.items():
            if not isinstance(info, dict):
                continue
            svc_lines.append(f"{name}: {st(info.get('state'))} — {info.get('detail') or ''}")
            for comp_name, comp in (info.get("components") or {}).items():
                ms = comp.get("ms")
                ms_text = f", {ms} мс" if ms is not None else ""
                detail = f" — {comp.get('detail')}" if comp.get("detail") else ""
                svc_lines.append(f"   • {comp_name}: {st(comp.get('state'))}{ms_text}{detail}")
        self.diag_services_label.setText("\n".join(svc_lines) or "Нет данных.")

        dc = data.get("discord_diag")
        if isinstance(dc, dict):
            lines = [f"Итог: {st(dc.get('state'))}"]
            for comp in (dc.get("components") or {}).values():
                if isinstance(comp, dict):
                    ms = comp.get("ms")
                    lines.append(
                        f"• {comp.get('label')}: {st(comp.get('state'))}"
                        + (f", {ms} мс" if ms is not None else "")
                        + (f" — {comp.get('error')}" if comp.get("error") else "")
                    )
            self.diag_discord_label.setText("\n".join(lines))
        else:
            self.diag_discord_label.setText("Нет данных — нажмите «Проверить Discord» или «Полная диагностика».")

        yt = data.get("youtube_diag")
        if isinstance(yt, dict):
            lines = [f"Итог: {st(yt.get('state'))} · трафик проверки: {yt.get('bytes', 0)} байт"]
            for comp in (yt.get("components") or {}).values():
                if isinstance(comp, dict):
                    ms = comp.get("ms")
                    extra = ""
                    if comp.get("bytes"):
                        extra += f", {comp.get('bytes')} байт"
                    if comp.get("speed_kbps"):
                        extra += f", {comp.get('speed_kbps')} КБ/с"
                    if comp.get("segments_total"):
                        extra += f", фрагменты {comp.get('segments_ok', 0)}/{comp.get('segments_total')}"
                    if comp.get("ttfb_ms") is not None:
                        extra += f", TTFB {comp.get('ttfb_ms')} мс"
                    lines.append(
                        f"• {comp.get('label')}: {st(comp.get('state'))}"
                        + (f", {ms} мс" if ms is not None else "")
                        + extra
                        + (f" — {comp.get('error')}" if comp.get("error") else "")
                    )
            self.diag_youtube_label.setText("\n".join(lines))
        else:
            self.diag_youtube_label.setText("Нет данных — нажмите «Проверить YouTube» или «Полная диагностика».")

        dns = data.get("dns")
        if isinstance(dns, list) and dns:
            lines = []
            for item in dns:
                lines.append(
                    f"• {item.get('name')} ({item.get('host')}): {item.get('status')} · "
                    f"системный DNS: {', '.join(item.get('system') or []) or '—'} · "
                    f"DoH: {', '.join(item.get('doh') or []) or '—'}"
                )
            self.diag_dns_label.setText("\n".join(lines))
        else:
            self.diag_dns_label.setText("Нет данных — нажмите «Полная диагностика».")

        route = data.get("route")
        if isinstance(route, dict):
            self.diag_route_label.setText(
                f"Активный маршрут: {route.get('route')} ({st(route.get('state'))})\n"
                f"Прямой YouTube: {'доступен' if route.get('direct_ok') else 'недоступен'} · "
                f"SOCKS5: {'OK' if route.get('socks_ok') else 'нет'} · "
                f"PAC: {'OK' if route.get('pac_ok') else 'нет'} · "
                f"usque: {'запущен' if route.get('usque_running') else 'не запущен'}\n"
                f"Политика PAC у браузеров: {', '.join(route.get('policy_applied') or []) or 'не применена'}"
            )
        else:
            self.diag_route_label.setText("Нет данных — нажмите «Полная диагностика».")

        proc = data.get("process") or {}
        usque = data.get("usque") or {}
        self.diag_process_label.setText(
            f"winws: {'PID ' + str(data.get('winws_pid')) if data.get('winws_running') else 'не запущен'}\n"
            f"usque: enabled={usque.get('enabled')}, port={usque.get('port')}, transport={usque.get('transport') or '—'}\n"
            f"Процесс менеджера: RAM {proc.get('ram_mb', 0)} МБ · CPU {proc.get('cpu_percent', 0)}% · "
            f"потоков: {proc.get('threads', 0)} · сеть: {data.get('network') or '—'}"
        )

    @staticmethod
    def _diag_activity_text(value: object) -> str:
        if not isinstance(value, dict) or not value.get("protected"):
            return "не активна"
        return "; ".join(str(item) for item in (value.get("reasons") or [])) or "активна"

    def _build_booster_tab(self) -> QWidget:
        content = QWidget()
        outer = QVBoxLayout(content)
        outer.setContentsMargins(10, 10, 10, 10)
        outer.setSpacing(10)

        intro = QLabel(
            "Игровые ускорители (бустеры) снижают пинг и потери пакетов: трафик игры идёт "
            "через оптимизированные серверы. Ниже — официальный GearUP Booster (закрытый, "
            "доступ по подписке; пробный период зависит от аккаунта и региона) и открытый "
            "аналог Netch с GitHub. Zapret Manager работает для них оболочкой: статус, "
            "установка, запуск, ссылки."
        )
        intro.setWordWrap(True)
        outer.addWidget(intro)

        gearup_box = QGroupBox("GearUP Booster — официальный ускоритель (подписка / пробный период)")
        gearup_layout = QVBoxLayout(gearup_box)
        gearup_layout.setContentsMargins(12, 12, 12, 12)
        gearup_layout.setSpacing(6)
        self.gearup_status_label = QLabel("Проверка…")
        self.gearup_status_label.setObjectName("footer")
        self.gearup_status_label.setWordWrap(True)
        gearup_layout.addWidget(self.gearup_status_label)
        gearup_description = QLabel(
            "Ускоритель для ПК-игр и консолей от GearUP (gearupbooster.com): собственные серверы, "
            "снижение пинга и потерь пакетов, поддержка 3000+ игр. Установщик (~34 МБ, "
            "актуальная версия 3.11.0) скачивается только с официальных доменов "
            "gearupbooster.com / gearupportal.com; если провайдер блокирует загрузку, оболочка "
            "пробует скачать через локальный WARP-туннель. Для стабильной работы GearUP оболочка "
            "автоматически прописывает рабочие адреса его доменов в hosts (местный DNS отдаёт "
            "недоступные Akamai-адреса) и сбрасывает кэш DNS. Доступ к ускорению платный "
            "(подписка VIP); бесплатный пробный период зависит от аккаунта и региона — "
            "у некоторых аккаунтов сразу предлагается тариф."
        )
        gearup_description.setWordWrap(True)
        gearup_layout.addWidget(gearup_description)
        gearup_warning = QLabel(
            "Совместимость с zapret: обход DPI обрабатывает только свои домены (YouTube, Discord, "
            "«Мои адреса»), а GearUP ускоряет трафик выбранных игр — они не пересекаются. GearUP "
            "ставит сетевые драйверы (WFP/LSP/TAP/WinTun); если после его включения обход всё же "
            "перестанет работать — watchdog сам переподберёт стратегию, а GearUP можно выключить "
            "из его трея."
        )
        gearup_warning.setWordWrap(True)
        gearup_warning.setStyleSheet("color:#b45309;")
        gearup_layout.addWidget(gearup_warning)
        gearup_buttons = QHBoxLayout()
        gearup_buttons.setSpacing(8)
        self.gearup_button = QPushButton("Установить GearUP")
        self.gearup_button.setObjectName("primary")
        self.gearup_button.setToolTip(
            "Скачать официальный установщик GearUP Booster и установить (тихо, в tools\\GearUPBooster)"
        )
        self.gearup_site_button = QPushButton("Сайт GearUP")
        self.gearup_site_button.setToolTip("Открыть официальный сайт gearupbooster.com")
        self.gearup_cancel_button = QPushButton("Отменить скачивание")
        self.gearup_cancel_button.hide()
        gearup_buttons.addWidget(self.gearup_button)
        gearup_buttons.addWidget(self.gearup_site_button)
        gearup_buttons.addWidget(self.gearup_cancel_button)
        gearup_buttons.addStretch(1)
        gearup_layout.addLayout(gearup_buttons)
        self.gearup_progress = QProgressBar()
        self.gearup_progress.setFixedHeight(14)
        self.gearup_progress.setTextVisible(True)
        self.gearup_progress.setRange(0, 100)
        self.gearup_progress.hide()
        gearup_layout.addWidget(self.gearup_progress)
        outer.addWidget(gearup_box)

        netch_box = QGroupBox("Netch — открытый аналог с GitHub (GPL-3.0)")
        netch_layout = QVBoxLayout(netch_box)
        netch_layout.setContentsMargins(12, 12, 12, 12)
        netch_layout.setSpacing(6)
        self.netch_status_label = QLabel("Проверка…")
        self.netch_status_label.setObjectName("footer")
        self.netch_status_label.setWordWrap(True)
        netch_layout.addWidget(self.netch_status_label)
        netch_description = QLabel(
            "Открытый игровой прокси-клиент для Windows x64 (github.com/netchx/netch, ~18 000 звёзд): "
            "маршрутизирует трафик выбранных игр и приложений через ваши прокси-серверы "
            "(Mihomo, sing-box, Xray), содержит сотни готовых игровых правил и умеет "
            "поднимать WinTun-туннель. Бесплатный, но собственных серверов-релеев не "
            "предоставляет — нужен свой прокси/VPN-сервер или подписка. Портативная сборка "
            "self-contained (~53 МБ) скачивается с GitHub и распаковывается в tools\\Netch; "
            "при первом запуске может потребоваться установка WinTun-драйвера (запуск от администратора)."
        )
        netch_description.setWordWrap(True)
        netch_layout.addWidget(netch_description)
        netch_buttons = QHBoxLayout()
        netch_buttons.setSpacing(8)
        self.netch_button = QPushButton("Скачать Netch")
        self.netch_button.setObjectName("primary")
        self.netch_button.setToolTip(
            "Скачать последнюю портативную сборку Netch с GitHub и распаковать в tools\\Netch"
        )
        self.netch_site_button = QPushButton("GitHub Netch")
        self.netch_site_button.setToolTip("Открыть репозиторий netchx/netch на GitHub")
        self.netch_cancel_button = QPushButton("Отменить скачивание")
        self.netch_cancel_button.hide()
        netch_buttons.addWidget(self.netch_button)
        netch_buttons.addWidget(self.netch_site_button)
        netch_buttons.addWidget(self.netch_cancel_button)
        netch_buttons.addStretch(1)
        netch_layout.addLayout(netch_buttons)
        self.netch_progress = QProgressBar()
        self.netch_progress.setFixedHeight(14)
        self.netch_progress.setTextVisible(True)
        self.netch_progress.setRange(0, 100)
        self.netch_progress.hide()
        netch_layout.addWidget(self.netch_progress)
        outer.addWidget(netch_box)

        note = QLabel(
            "Другие открытые варианты: lagvex (MIT, WinTun + собственный VPS-релей: "
            "github.com/ThanhNguyxnOrg/lagvex) — требует развернуть релей на своём VPS. "
            "Готовых бесплатных открытых серверов-релеев, как у GearUP, не существует: "
            "ускорители работают на инфраструктуре провайдера."
        )
        note.setWordWrap(True)
        note.setObjectName("footer")
        outer.addWidget(note)
        outer.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(content)
        return scroll

    def _build_strategies_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.bench_button = QPushButton("Найти лучшую стратегию")
        self.bench_button.setObjectName("primary")
        self.bench_button.setToolTip(
            "Полный перебор всех general*.bat с выбором лучшей"
        )
        self.stop_button = QPushButton("Остановить обход")
        self.cancel_button = QPushButton("Отменить перебор")
        self.cancel_button.hide()
        self.rescan_button = QPushButton("Обновить список")
        self.export_csv_button = QPushButton("Экспорт CSV")
        for button in (
            self.bench_button,
            self.stop_button,
            self.cancel_button,
            self.rescan_button,
            self.export_csv_button,
        ):
            buttons.addWidget(button)
        buttons.addStretch(1)
        layout.addLayout(buttons)

        options_row = QHBoxLayout()
        options_row.setSpacing(8)
        option_title = QLabel("Force TCP")
        option_title.setObjectName("optionTitle")
        self.force_tcp_switch = ToggleSwitch()
        self.force_tcp_switch.setToolTip(
            "Блокирует QUIC (UDP 443) в браузерах через брандмауэр Windows, "
            "чтобы YouTube шёл по TCP. Перезапустите браузер после включения. "
            "Правила удаляются при выходе из приложения."
        )
        self.force_tcp_state = QLabel("OFF")
        self.force_tcp_state.setObjectName("optionState")
        options_row.addWidget(option_title)
        options_row.addWidget(self.force_tcp_switch)
        options_row.addWidget(self.force_tcp_state)
        options_row.addSpacing(22)
        rutracker_title = QLabel("Rutracker")
        rutracker_title.setObjectName("optionTitle")
        self.rutracker_switch = ToggleSwitch()
        self.rutracker_switch.setToolTip(
            "Добавляет rutracker.org и rutracker.net в список обхода zapret "
            "и перезапускает текущую стратегию."
        )
        self.rutracker_state = QLabel("OFF")
        self.rutracker_state.setObjectName("optionState")
        options_row.addWidget(rutracker_title)
        options_row.addWidget(self.rutracker_switch)
        options_row.addWidget(self.rutracker_state)
        options_row.addStretch(1)
        layout.addLayout(options_row)

        option_hint = QLabel(
            "Ускоряет YouTube при просадках: переходит с QUIC на TCP. "
            "После включения необходимо перезагрузить браузер."
        )
        option_hint.setObjectName("footer")
        option_hint.setWordWrap(True)
        layout.addWidget(option_hint)

        rutracker_hint = QLabel(
            "Rutracker: добавляет rutracker.org и rutracker.net в список обхода. "
            "После переключения текущая стратегия перезапускается."
        )
        rutracker_hint.setObjectName("footer")
        rutracker_hint.setWordWrap(True)
        layout.addWidget(rutracker_hint)

        self.progress = QProgressBar()
        self.progress.setTextVisible(True)
        self.progress.setFixedHeight(16)
        self.progress.setRange(0, 1)
        self.progress.setValue(0)
        self.progress.hide()
        layout.addWidget(self.progress)

        find_row = QHBoxLayout()
        find_row.setSpacing(6)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Поиск по стратегии или статусу…")
        self.search_edit.setClearButtonEnabled(True)
        find_row.addWidget(self.search_edit, 1)
        layout.addLayout(find_row)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            ["Стратегия", "Статус", "Успех", "Задержка", "Оценка", "Проверена"]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in range(1, 6):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setColumnWidth(0, 320)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.setSortingEnabled(False)
        self._sort_column: int | None = None
        self._sort_order = Qt.SortOrder.AscendingOrder
        header.sectionClicked.connect(self._on_header_clicked)
        layout.addWidget(self.table, 1)

        row = QHBoxLayout()
        self.apply_button = QPushButton("Применить выбранную стратегию")
        self.apply_button.setEnabled(False)
        self.reconnect_button = QPushButton("Переподключить")
        self.reconnect_button.setToolTip("Перезапустить текущую стратегию")
        hint = QLabel("Двойной клик по строке тоже применяет стратегию")
        hint.setObjectName("footer")
        row.addWidget(self.apply_button)
        row.addWidget(self.reconnect_button)
        row.addWidget(hint, 1)
        layout.addLayout(row)
        return widget

    def _build_logs_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        top = QHBoxLayout()
        open_logs = QPushButton("Открыть папку логов")
        clear_button = QPushButton("Очистить окно")
        export_button = QPushButton("Экспорт…")
        self.log_level = QComboBox()
        self.log_level.addItems(["Все", "INFO", "WARN", "ERROR", "DEBUG"])
        self.log_search = QLineEdit()
        self.log_search.setPlaceholderText("Поиск в логе…")
        self.log_search.setClearButtonEnabled(True)
        self.log_search.setMaximumWidth(240)
        top.addWidget(open_logs)
        top.addWidget(export_button)
        top.addWidget(self.log_level)
        top.addWidget(self.log_search)
        top.addWidget(clear_button)
        top.addStretch(1)
        layout.addLayout(top)

        file_row = QHBoxLayout()
        file_row.setSpacing(6)
        file_row.addWidget(QLabel("Запись:"))
        self.log_record_level = QComboBox()
        self.log_record_level.addItems(["DEBUG", "INFO", "WARN", "ERROR"])
        self.log_record_level.setToolTip("Минимальный уровень, который пишется в файл")
        file_row.addWidget(self.log_record_level)
        file_row.addWidget(QLabel("Хранить:"))
        self.log_keep_spin = QSpinBox()
        self.log_keep_spin.setRange(1, 365)
        self.log_keep_spin.setSuffix(" дн.")
        file_row.addWidget(self.log_keep_spin)
        file_row.addWidget(QLabel("Файл:"))
        self.log_max_spin = QSpinBox()
        self.log_max_spin.setRange(1, 100)
        self.log_max_spin.setSuffix(" МБ")
        file_row.addWidget(self.log_max_spin)
        file_row.addWidget(QLabel("Всего:"))
        self.log_total_spin = QSpinBox()
        self.log_total_spin.setRange(50, 2000)
        self.log_total_spin.setSuffix(" МБ")
        file_row.addWidget(self.log_total_spin)
        self.log_archive_check = QCheckBox("Архив старых")
        file_row.addWidget(self.log_archive_check)
        file_row.addStretch(1)
        layout.addLayout(file_row)

        group_row = QHBoxLayout()
        group_row.setSpacing(6)
        self.log_usage = QLabel("")
        self.log_usage.setObjectName("footer")
        group_row.addWidget(self.log_usage, 1)
        self.log_load_button = QPushButton("Загрузить сегодня")
        self.log_diag_button = QPushButton("Диагностика…")
        group_row.addWidget(self.log_load_button)
        group_row.addWidget(self.log_diag_button)
        group_row.addWidget(QLabel("Фильтр:"))
        self.log_group = QComboBox()
        self.log_group.addItems(
            ["Все", "winws", "Telegram", "YouTube", "Discord", "Обновления", "Ошибки"]
        )
        group_row.addWidget(self.log_group)
        layout.addLayout(group_row)

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(5000)
        self.log_view.setObjectName("logView")
        font = QFont("Consolas", 9)
        font.setStyleHint(QFont.StyleHint.Monospace)
        self.log_view.setFont(font)
        layout.addWidget(self.log_view, 1)

        open_logs.clicked.connect(self._open_logs_folder)
        export_button.clicked.connect(self._export_logs)
        clear_button.clicked.connect(self._clear_logs)
        self.log_level.currentIndexChanged.connect(self._render_logs)
        self.log_search.textChanged.connect(self._render_logs)
        self.log_group.currentIndexChanged.connect(self._render_logs)
        self.log_load_button.clicked.connect(self._load_today_log)
        self.log_diag_button.clicked.connect(self._collect_diagnostics)
        self.log_record_level.currentIndexChanged.connect(self._apply_log_settings)
        self.log_keep_spin.valueChanged.connect(self._apply_log_settings)
        self.log_max_spin.valueChanged.connect(self._apply_log_settings)
        self.log_total_spin.valueChanged.connect(self._apply_log_settings)
        self.log_archive_check.toggled.connect(self._apply_log_settings)
        self._load_log_settings()
        return widget

    def _build_settings_tab(self) -> QWidget:
        content = QWidget()
        outer = QVBoxLayout(content)
        outer.setContentsMargins(10, 10, 10, 10)
        outer.setSpacing(10)

        search_box = QGroupBox("Поиск и мониторинг")
        form = QFormLayout(search_box)
        form.setSpacing(8)

        self.quick_check = QCheckBox("Быстрый поиск: останавливаться на первой рабочей стратегии")
        self.watchdog_check = QCheckBox("Следить за соединением и переподключаться при сбоях")
        self.interval_spin = QSpinBox()
        self.interval_spin.setRange(10, 120)
        self.interval_spin.setSuffix(" с")
        self.fail_spin = QSpinBox()
        self.fail_spin.setRange(1, 5)
        self.fail_spin.setSuffix(" проверки")
        self.timeout_spin = QDoubleSpinBox()
        self.timeout_spin.setRange(2.0, 10.0)
        self.timeout_spin.setSingleStep(0.5)
        self.timeout_spin.setDecimals(1)
        self.timeout_spin.setSuffix(" с")
        self.wait_spin = QDoubleSpinBox()
        self.wait_spin.setRange(1.0, 10.0)
        self.wait_spin.setSingleStep(0.5)
        self.wait_spin.setDecimals(1)
        self.wait_spin.setSuffix(" с")
        self.rate_spin = QDoubleSpinBox()
        self.rate_spin.setRange(0.3, 1.0)
        self.rate_spin.setSingleStep(0.05)
        self.rate_spin.setDecimals(2)
        self.minimized_check = QCheckBox("Запускать свёрнутым в трей")
        self.autostart_check = QCheckBox("Автозапуск вместе с Windows (Планировщик, без UAC)")
        self.extra_check = QCheckBox(
            "Проверять Telegram, WhatsApp, Instagram (полная проверка)"
        )
        self.extra_check.setToolTip(
            "Домены сервисов добавляются в list-general-user.txt, а в статусе видно, "
            "какие из них недоступны."
        )
        self.ipset_check = QCheckBox(
            "IPSet-фильтр: обход по IP-адресам (Telegram, Instagram, WhatsApp)"
        )
        self.ipset_check.setToolTip(
            "Подключает полный список lists/ipset-all.txt вместо заглушки. "
            "Нужен сервисам, которые соединяются по IP, а не по домену. "
            "Выключите, если какой-то сайт начал открываться хуже."
        )
        self.youtube_ws_combo = QComboBox()
        for label, value in (
            ("Авто (по zapret)", "auto"),
            ("Выключен", "disabled"),
            ("ws-fake", "ws-fake"),
            ("ws-disorder", "ws-disorder"),
            ("ws-disorder2", "ws-disorder2"),
        ):
            self.youtube_ws_combo.addItem(label, value)
        self.youtube_ws_combo.setToolTip(
            "Режим YouTube WS из service.bat. Меняет utils\\youtube_ws.enabled "
            "и перезапускает стратегию."
        )
        self.notify_errors_check = QCheckBox("Уведомлять только об ошибках")
        self.notify_fullscreen_check = QCheckBox(
            "Не беспокоить в полноэкранном режиме"
        )
        self.theme_combo = QComboBox()
        self.theme_combo.addItem("Светлая", "light")
        self.theme_combo.addItem("Тёмная", "dark")
        self.theme_combo.addItem("Системная", "system")
        form.addRow(self.quick_check)
        form.addRow(self.watchdog_check)
        form.addRow("Интервал проверки", self.interval_spin)
        form.addRow("Сбоев подряд до переключения", self.fail_spin)
        form.addRow("Таймаут запроса", self.timeout_spin)
        form.addRow("Ожидание инициализации winws", self.wait_spin)
        form.addRow("Минимальная доля успешных проверок", self.rate_spin)
        form.addRow(self.minimized_check)
        form.addRow(self.autostart_check)
        form.addRow(self.extra_check)
        form.addRow(self.ipset_check)
        form.addRow("YouTube WS", self.youtube_ws_combo)
        form.addRow(self.notify_errors_check)
        form.addRow(self.notify_fullscreen_check)
        form.addRow("Тема", self.theme_combo)
        outer.addWidget(search_box)

        path_box = QGroupBox("Папка zapret-discord-youtube")
        path_layout = QVBoxLayout(path_box)
        path_row = QHBoxLayout()
        self.path_edit = QLineEdit()
        self.path_edit.setReadOnly(True)
        choose_button = QPushButton("Выбрать папку…")
        open_button = QPushButton("Открыть")
        path_row.addWidget(self.path_edit, 1)
        path_row.addWidget(choose_button)
        path_row.addWidget(open_button)
        path_layout.addLayout(path_row)
        note = QLabel(
            "Нужны файлы general*.bat, bin\\winws.exe, lists\\. "
            "Смена папки перезапускает подбор стратегии."
        )
        note.setObjectName("footer")
        note.setWordWrap(True)
        path_layout.addWidget(note)
        outer.addWidget(path_box)

        updates_box = QGroupBox("Обновления zapret")
        updates_layout = QVBoxLayout(updates_box)
        updates_layout.setSpacing(8)

        self.app_version_label = QLabel(f"{APP_NAME} {APP_VERSION}")
        self.app_version_label.setObjectName("strategyName")
        updates_layout.addWidget(self.app_version_label)

        location_row = QHBoxLayout()
        location_label = QLabel(f"Папка программы: {paths.app_dir()}")
        location_label.setObjectName("footer")
        location_label.setWordWrap(True)
        location_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        location_row.addWidget(location_label, 1)
        open_program = QPushButton("Открыть")
        open_program.setToolTip("Показать папку, из которой запущено приложение")
        open_data = QPushButton("Данные")
        open_data.setToolTip("Показать папку с config.json и логами")
        location_row.addWidget(open_program)
        location_row.addWidget(open_data)
        updates_layout.addLayout(location_row)
        open_program.clicked.connect(
            lambda: QDesktopServices.openUrl(
                QUrl.fromLocalFile(str(paths.app_dir()))
            )
        )
        open_data.clicked.connect(
            lambda: QDesktopServices.openUrl(
                QUrl.fromLocalFile(str(paths.data_dir()))
            )
        )

        self.zapret_version_label = QLabel(
            f"Установленная версия zapret: {self.controller.zapret_version or 'неизвестно'}"
        )
        self.zapret_version_label.setObjectName("footer")
        updates_layout.addWidget(self.zapret_version_label)

        updates_row = QHBoxLayout()
        self.check_updates_button = QPushButton("Проверить обновления")
        self.install_update_button = QPushButton("Обновить zapret")
        self.install_update_button.setObjectName("primary")
        self.install_update_button.hide()
        self.manager_check_button = QPushButton("Проверить менеджер")
        self.manager_update_button = QPushButton("Обновить менеджер")
        self.manager_update_button.setObjectName("primary")
        self.manager_update_button.hide()
        self.restore_button = QPushButton("Откатить zapret")
        self.restore_button.setToolTip(
            "Восстановить предыдущую версию zapret из резервной копии"
        )
        if not updater.list_backups(paths.data_dir() / "backup"):
            self.restore_button.hide()
        updates_row.addWidget(self.check_updates_button)
        updates_row.addWidget(self.install_update_button)
        updates_row.addWidget(self.manager_check_button)
        updates_row.addWidget(self.manager_update_button)
        updates_row.addWidget(self.restore_button)
        updates_row.addStretch(1)
        updates_layout.addLayout(updates_row)

        self.update_status_label = QLabel(
            "Проверка выполняется при запуске (не чаще раза в сутки) и ежедневно в 9:00."
        )
        self.update_status_label.setObjectName("footer")
        self.update_status_label.setWordWrap(True)
        updates_layout.addWidget(self.update_status_label)

        self.auto_update_check = QCheckBox(
            "Устанавливать обновления zapret автоматически"
        )
        self.auto_update_check.setToolTip(
            "Если включено, найденное обновление скачивается и устанавливается без вопроса. "
            "Перед установкой winws.exe останавливается, после — выполняется новый подбор."
        )
        updates_layout.addWidget(self.auto_update_check)
        outer.addWidget(updates_box)

        self.telegram_box = QGroupBox("Telegram")
        telegram_layout = QVBoxLayout(self.telegram_box)
        telegram_layout.setSpacing(8)
        telegram_note = QLabel(
            "Веб-версия Telegram (t.me, web.telegram.org) идёт через hosts "
            "(блок Hosts выше). Десктопному Telegram (MTProto) обход DPI не помогает: "
            "вставьте ссылку MTProto- или SOCKS5-прокси (tg://… или host:port:secret), "
            "проверьте и откройте её в Telegram."
        )
        telegram_note.setObjectName("footer")
        telegram_note.setWordWrap(True)
        telegram_layout.addWidget(telegram_note)

        self.telegram_proxy_edit = QLineEdit()
        self.telegram_proxy_edit.setPlaceholderText(
            "tg://proxy?server=…&port=443&secret=…   или   host:port:secret"
        )
        self.telegram_proxy_edit.setText(self.controller.config.telegram_proxy)
        telegram_layout.addWidget(self.telegram_proxy_edit)

        telegram_row = QHBoxLayout()
        self.telegram_check_button = QPushButton("Проверить прокси")
        self.telegram_open_button = QPushButton("Открыть в Telegram")
        telegram_row.addWidget(self.telegram_check_button)
        telegram_row.addWidget(self.telegram_open_button)
        telegram_row.addStretch(1)
        telegram_layout.addLayout(telegram_row)

        self.telegram_status_label = QLabel("")
        self.telegram_status_label.setObjectName("footer")
        self.telegram_status_label.setWordWrap(True)
        telegram_layout.addWidget(self.telegram_status_label)
        outer.addWidget(self.telegram_box)

        hosts_box = QGroupBox("Hosts: Telegram и Discord (Flowseal)")
        hosts_layout = QVBoxLayout(hosts_box)
        hosts_layout.setSpacing(8)
        hosts_note = QLabel(
            "Приложение скачивает .service/hosts из Flowseal/zapret-discord-youtube и обновляет "
            "блок «# ZapretManager Telegram/Discord begin … end» в "
            "C:\\Windows\\System32\\drivers\\etc\\hosts: при запуске, ежедневно в 9:00 и по кнопке. "
            "Нужен для веб-версии Telegram (t.me, web.telegram.org) и голосового чата Discord; "
            "остальные записи hosts (Tailscale, GearUP и ваши) не затрагиваются."
        )
        hosts_note.setObjectName("footer")
        hosts_note.setWordWrap(True)
        hosts_layout.addWidget(hosts_note)

        self.hosts_auto_check = QCheckBox(
            "Обновлять hosts автоматически (при запуске и раз в сутки)"
        )
        self.hosts_auto_check.setToolTip(
            "Проверять .service/hosts на GitHub и обновлять блок Telegram/Discord в hosts, "
            "если он изменился. Кэш DNS сбрасывается автоматически."
        )
        hosts_layout.addWidget(self.hosts_auto_check)

        self.hosts_status_label = QLabel("Проверка…")
        self.hosts_status_label.setObjectName("footer")
        self.hosts_status_label.setWordWrap(True)
        hosts_layout.addWidget(self.hosts_status_label)

        hosts_row = QHBoxLayout()
        self.hosts_update_button = QPushButton("Обновить hosts сейчас")
        self.hosts_update_button.setToolTip(
            "Скачать свежий .service/hosts с GitHub и обновить блок Telegram/Discord в hosts"
        )
        self.hosts_source_button = QPushButton("Открыть .service/hosts")
        self.hosts_source_button.setToolTip("Открыть исходный файл на GitHub")
        hosts_row.addWidget(self.hosts_update_button)
        hosts_row.addWidget(self.hosts_source_button)
        hosts_row.addStretch(1)
        hosts_layout.addLayout(hosts_row)
        outer.addWidget(hosts_box)

        ipset_box = QGroupBox("IPSet: список адресов (Flowseal .service/ipset-service.txt)")
        ipset_layout = QVBoxLayout(ipset_box)
        ipset_layout.setSpacing(8)
        ipset_note = QLabel(
            "Приложение скачивает .service/ipset-service.txt из Flowseal/zapret-discord-youtube "
            "и обновляет lists\\ipset-all.txt (и ipset-all.txt.backup): при запуске, ежедневно "
            "в 9:00 и по кнопке. Текущий режим IPSet сохраняется: loaded — полный список, "
            "none — заглушка 203.0.113.113/32, any — пустой файл (свежий список кладётся "
            "в .backup). Нужен для обхода сервисов, подключающихся по IP."
        )
        ipset_note.setObjectName("footer")
        ipset_note.setWordWrap(True)
        ipset_layout.addWidget(ipset_note)

        self.ipset_auto_check = QCheckBox(
            "Обновлять IPSet-список автоматически (при запуске и раз в сутки)"
        )
        self.ipset_auto_check.setToolTip(
            "Проверять .service/ipset-service.txt на GitHub и обновлять списки IPSet, "
            "если они изменились. Настройка «IPSet-фильтр» при этом не меняется."
        )
        ipset_layout.addWidget(self.ipset_auto_check)

        self.ipset_status_label = QLabel("Проверка…")
        self.ipset_status_label.setObjectName("footer")
        self.ipset_status_label.setWordWrap(True)
        ipset_layout.addWidget(self.ipset_status_label)

        ipset_row = QHBoxLayout()
        self.ipset_update_button = QPushButton("Обновить IPSet сейчас")
        self.ipset_update_button.setToolTip(
            "Скачать свежий .service/ipset-service.txt с GitHub и обновить lists\\ipset-all.txt"
        )
        self.ipset_source_button = QPushButton("Открыть .service/ipset-service.txt")
        self.ipset_source_button.setToolTip("Открыть исходный файл на GitHub")
        ipset_row.addWidget(self.ipset_update_button)
        ipset_row.addWidget(self.ipset_source_button)
        ipset_row.addStretch(1)
        ipset_layout.addLayout(ipset_row)
        outer.addWidget(ipset_box)

        protection_box = QGroupBox("Защита активного соединения")
        protection_layout = QVBoxLayout(protection_box)
        protection_layout.setSpacing(6)
        protection_note = QLabel(
            "Во время полноэкранной игры и активного голосового чата Discord "
            "необязательные переключения стратегии, перебор и автообновления откладываются, "
            "чтобы не оборвать рабочее соединение. Аварийный перезапуск упавшего winws остаётся."
        )
        protection_note.setObjectName("footer")
        protection_note.setWordWrap(True)
        protection_layout.addWidget(protection_note)
        self.protect_active_check = QCheckBox(
            "Автоматически защищать активное соединение (игра/голос Discord)"
        )
        self.protect_manual_check = QCheckBox(
            "Ручная защита соединения (не переключать стратегию)"
        )
        protection_layout.addWidget(self.protect_active_check)
        protection_layout.addWidget(self.protect_manual_check)
        outer.addWidget(protection_box)

        info_box = QGroupBox("Служебное")
        info_layout = QVBoxLayout(info_box)
        self.config_label = QLabel()
        self.config_label.setObjectName("footer")
        self.config_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        info_layout.addWidget(self.config_label)
        admin_label = QLabel(
            "Приложению нужны права администратора: WinDivert и winws.exe работают "
            "на уровне сетевого драйвера."
        )
        admin_label.setObjectName("footer")
        admin_label.setWordWrap(True)
        info_layout.addWidget(admin_label)
        outer.addWidget(info_box)
        outer.addStretch(1)

        choose_button.clicked.connect(self._choose_root)
        open_button.clicked.connect(self._open_root)
        self.check_updates_button.clicked.connect(
            lambda: self.controller.check_updates(True)
        )
        self.install_update_button.clicked.connect(self.controller.install_update)
        self.manager_check_button.clicked.connect(
            lambda: self.controller.check_manager_updates(True)
        )
        self.manager_update_button.clicked.connect(
            self.controller.install_manager_update
        )
        self.restore_button.clicked.connect(self._restore_zapret)
        self.telegram_proxy_edit.editingFinished.connect(self._save_telegram_proxy)
        self.telegram_check_button.clicked.connect(
            lambda: self.controller.check_telegram_proxy(
                self.telegram_proxy_edit.text()
            )
        )
        self.telegram_open_button.clicked.connect(self._open_telegram_proxy)

        apply_row = QHBoxLayout()
        self.settings_dirty_label = QLabel("")
        self.settings_dirty_label.setObjectName("footer")
        self.settings_apply_button = QPushButton("Применить настройки")
        self.settings_apply_button.setObjectName("primary")
        self.settings_reset_button = QPushButton("Отменить изменения")
        apply_row.addWidget(self.settings_dirty_label, 1)
        apply_row.addWidget(self.settings_reset_button)
        apply_row.addWidget(self.settings_apply_button)
        outer.addLayout(apply_row)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(content)
        self.settings_scroll = scroll
        return scroll

    # --------------------------------------------------------------- signals
    def _connect_signals(self) -> None:
        self.bench_button.clicked.connect(self.start_full_benchmark)
        self.reconnect_button.clicked.connect(self.controller.reconnect)
        self.stop_button.clicked.connect(self.controller.stop_bypass)
        self.cancel_button.clicked.connect(self.controller.cancel_benchmark)
        self.rescan_button.clicked.connect(self.controller.rescan)
        self.export_csv_button.clicked.connect(self._export_csv)
        self.apply_button.clicked.connect(self._apply_selected)
        self.table.itemSelectionChanged.connect(self._selection_changed)
        self.table.itemDoubleClicked.connect(lambda _item: self._apply_selected())
        self.table.customContextMenuRequested.connect(self._table_menu)
        self.search_edit.textChanged.connect(self._filter_table)

        self.controller.log_line.connect(self._append_log)
        self.controller.status_changed.connect(self._update_status)
        self.controller.strategy_changed.connect(self._update_strategy)
        self.controller.strategies_changed.connect(lambda _items: self._refresh_table())
        self.controller.ratings_changed.connect(lambda _rows: self._refresh_table())
        self.controller.progress.connect(self._on_progress)
        self.controller.autostart_changed.connect(self._on_autostart_state)

        self.quick_check.toggled.connect(self._mark_settings_dirty)
        self.watchdog_check.toggled.connect(self._mark_settings_dirty)
        self.interval_spin.valueChanged.connect(self._mark_settings_dirty)
        self.fail_spin.valueChanged.connect(self._mark_settings_dirty)
        self.timeout_spin.valueChanged.connect(self._mark_settings_dirty)
        self.wait_spin.valueChanged.connect(self._mark_settings_dirty)
        self.rate_spin.valueChanged.connect(self._mark_settings_dirty)
        self.minimized_check.toggled.connect(self._mark_settings_dirty)
        self.extra_check.toggled.connect(self._mark_settings_dirty)
        self.ipset_check.toggled.connect(self._mark_settings_dirty)
        self.force_tcp_switch.toggled.connect(self._update_force_tcp_state)
        self.force_tcp_switch.toggled.connect(self._apply_settings)
        self.rutracker_switch.toggled.connect(self._update_rutracker_state)
        self.rutracker_switch.toggled.connect(self._apply_settings)
        self.auto_update_check.toggled.connect(self._mark_settings_dirty)
        self.hosts_auto_check.toggled.connect(self._mark_settings_dirty)
        self.ipset_auto_check.toggled.connect(self._mark_settings_dirty)
        self.protect_active_check.toggled.connect(self._mark_settings_dirty)
        self.protect_manual_check.toggled.connect(self._mark_settings_dirty)
        self.autostart_check.toggled.connect(self._on_autostart_toggled)
        self.youtube_ws_combo.currentIndexChanged.connect(self._mark_settings_dirty)
        self.notify_errors_check.toggled.connect(self._mark_settings_dirty)
        self.notify_fullscreen_check.toggled.connect(self._mark_settings_dirty)
        self.theme_combo.currentIndexChanged.connect(self._mark_settings_dirty)
        self.settings_apply_button.clicked.connect(self._apply_settings)
        self.settings_reset_button.clicked.connect(self._load_settings)
        self.discord_button.clicked.connect(self._discord_action)
        self.discord_cancel_button.clicked.connect(self.controller.cancel_download)
        self.bcu_button.clicked.connect(self._bcu_action)
        self.bcu_update_button.clicked.connect(self.controller.update_bcu)
        self.bcu_remove_button.clicked.connect(self._remove_bcu)
        self.bcu_cancel_button.clicked.connect(self.controller.cancel_download)
        self.addon_catalog_button.clicked.connect(self._show_addon_catalog)
        self.booster_button.clicked.connect(self.open_booster)
        self.gearup_button.clicked.connect(self._gearup_action)
        self.gearup_site_button.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl(gearup.SITE_URL))
        )
        self.gearup_cancel_button.clicked.connect(self.controller.cancel_download)
        self.netch_button.clicked.connect(self._netch_action)
        self.netch_site_button.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl(netch.REPO_URL))
        )
        self.netch_cancel_button.clicked.connect(self.controller.cancel_download)
        self.youtube_proxy_check.toggled.connect(self._on_youtube_proxy_toggled)
        self.hosts_update_button.clicked.connect(self._hosts_update_action)
        self.hosts_source_button.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl(flowseal_hosts.PAGE_URL))
        )
        self.diag_quick_button.clicked.connect(
            lambda: self.controller.run_diagnostics("quick")
        )
        self.diag_full_button.clicked.connect(
            lambda: self.controller.run_diagnostics("full")
        )
        self.diag_discord_button.clicked.connect(self.controller.check_discord)
        self.diag_youtube_button.clicked.connect(self.controller.check_youtube)
        self.diag_reconnect_button.clicked.connect(self.controller.reconnect)
        self.diag_restore_button.clicked.connect(
            self.controller.restore_working_configuration
        )
        self.diag_export_button.clicked.connect(self._collect_diagnostics)
        self.ipset_update_button.clicked.connect(self._ipset_update_action)
        self.ipset_source_button.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl(ipset_sync.PAGE_URL))
        )

        self.controller.update_available.connect(self._on_update_available)
        self.controller.bcu_changed.connect(self._on_bcu_changed)
        self.controller.discord_changed.connect(self._on_discord_changed)
        self.controller.gearup_changed.connect(self._on_gearup_changed)
        self.controller.netch_changed.connect(self._on_netch_changed)
        self.controller.hosts_sync_finished.connect(self._on_hosts_sync_finished)
        self.controller.ipset_sync_finished.connect(self._on_ipset_sync_finished)
        self.controller.diagnostics_updated.connect(self._on_diagnostics_updated)
        self.controller.gearup_drivers_changed.connect(
            lambda _drivers: self._refresh_gearup()
        )
        self.controller.youtube_proxy_changed.connect(self._on_youtube_proxy_changed)
        self.controller.bcu_update_available.connect(self._on_bcu_update)
        self.controller.download_progress.connect(self._on_download_progress)
        self.controller.custom_sites_changed.connect(
            lambda _sites: self._refresh_sites_menu()
        )
        self.controller.site_status_changed.connect(
            lambda _status: self._refresh_sites_menu()
        )
        self.controller.game_server_status.connect(self._on_game_server_status)
        self.controller.zapret_version_changed.connect(self._on_zapret_version)
        self.controller.telegram_status.connect(self._on_telegram_status)
        self.controller.services_changed.connect(self._update_services)
        self.controller.manager_update_available.connect(self._on_manager_update)
        self.controller.quit_requested.connect(
            lambda: QApplication.instance().quit()
            if QApplication.instance() is not None
            else None
        )

    # ---------------------------------------------------------------- helpers
    def _load_settings(self) -> None:
        settings = self.controller.config.settings
        widgets = (
            self.quick_check,
            self.watchdog_check,
            self.interval_spin,
            self.fail_spin,
            self.timeout_spin,
            self.wait_spin,
            self.rate_spin,
            self.minimized_check,
            self.autostart_check,
            self.extra_check,
            self.ipset_check,
            self.force_tcp_switch,
            self.rutracker_switch,
            self.auto_update_check,
            self.hosts_auto_check,
            self.ipset_auto_check,
            self.protect_active_check,
            self.protect_manual_check,
            self.youtube_ws_combo,
            self.notify_errors_check,
            self.notify_fullscreen_check,
            self.theme_combo,
        )
        for widget in widgets:
            widget.blockSignals(True)
        try:
            self.quick_check.setChecked(settings.quick_search)
            self.watchdog_check.setChecked(settings.watchdog_enabled)
            self.interval_spin.setValue(settings.check_interval)
            self.fail_spin.setValue(settings.fail_threshold)
            self.timeout_spin.setValue(settings.request_timeout)
            self.wait_spin.setValue(settings.bench_wait)
            self.rate_spin.setValue(settings.min_success_rate)
            self.minimized_check.setChecked(settings.start_minimized)
            self.autostart_check.setChecked(settings.autostart)
            self.extra_check.setChecked(settings.extra_services)
            self.ipset_check.setChecked(settings.ipset_mode)
            self.force_tcp_switch.setChecked(settings.force_tcp)
            self._update_force_tcp_state(settings.force_tcp)
            self.rutracker_switch.setChecked(settings.rutracker)
            self._update_rutracker_state(settings.rutracker)
            self.auto_update_check.setChecked(settings.auto_update)
            self.hosts_auto_check.setChecked(settings.hosts_auto_update)
            self.ipset_auto_check.setChecked(settings.ipset_auto_update)
            self.protect_active_check.setChecked(settings.protect_active)
            self.protect_manual_check.setChecked(settings.protect_manual)
            index = self.youtube_ws_combo.findData(settings.youtube_ws)
            if index >= 0:
                self.youtube_ws_combo.setCurrentIndex(index)
            self.notify_errors_check.setChecked(settings.notify_errors_only)
            self.notify_fullscreen_check.setChecked(settings.notify_fullscreen)
            index = self.theme_combo.findData(settings.theme)
            if index >= 0:
                self.theme_combo.setCurrentIndex(index)
        finally:
            for widget in widgets:
                widget.blockSignals(False)
        self.config_label.setText(
            f"config.json: {self.controller.config.path}\nЛоги: {paths.logs_dir()}"
        )
        self._apply_theme(settings.theme)

    def _update_force_tcp_state(self, checked: bool) -> None:
        self.force_tcp_state.setText("ON" if checked else "OFF")
        color = "#15803d" if checked else "#64748b"
        self.force_tcp_state.setStyleSheet(f"color: {color};")

    def _update_rutracker_state(self, checked: bool) -> None:
        self.rutracker_state.setText("ON" if checked else "OFF")
        color = "#15803d" if checked else "#64748b"
        self.rutracker_state.setStyleSheet(f"color: {color};")

    def _mark_settings_dirty(self, *_args) -> None:
        if hasattr(self, "settings_dirty_label"):
            self.settings_dirty_label.setText("Есть несохранённые изменения")

    def _apply_theme(self, theme: object) -> None:
        app = QApplication.instance()
        if app is None:
            return
        value = str(theme or "light")
        apply_theme(app, self._base_style, value)

    def _apply_settings(self) -> None:
        self.controller.update_settings(
            quick_search=self.quick_check.isChecked(),
            watchdog_enabled=self.watchdog_check.isChecked(),
            check_interval=self.interval_spin.value(),
            fail_threshold=self.fail_spin.value(),
            request_timeout=self.timeout_spin.value(),
            bench_wait=self.wait_spin.value(),
            min_success_rate=self.rate_spin.value(),
            start_minimized=self.minimized_check.isChecked(),
            extra_services=self.extra_check.isChecked(),
            ipset_mode=self.ipset_check.isChecked(),
            force_tcp=self.force_tcp_switch.isChecked(),
            rutracker=self.rutracker_switch.isChecked(),
            auto_update=self.auto_update_check.isChecked(),
            hosts_auto_update=self.hosts_auto_check.isChecked(),
            ipset_auto_update=self.ipset_auto_check.isChecked(),
            protect_active=self.protect_active_check.isChecked(),
            protect_manual=self.protect_manual_check.isChecked(),
            youtube_ws=self.youtube_ws_combo.currentData(),
            notify_errors_only=self.notify_errors_check.isChecked(),
            notify_fullscreen=self.notify_fullscreen_check.isChecked(),
            theme=self.theme_combo.currentData(),
        )
        self._load_settings()
        self._apply_theme(self.theme_combo.currentData())
        if hasattr(self, "settings_dirty_label"):
            self.settings_dirty_label.setText("")

    def _on_autostart_toggled(self, checked: bool) -> None:
        ok, message = self.controller.set_autostart(checked)
        if not ok:
            QMessageBox.warning(self, "Автозапуск", f"Не удалось изменить автозапуск:\n{message}")
        self._on_autostart_state(self.controller.config.settings.autostart)

    def _on_autostart_state(self, enabled: bool) -> None:
        self.autostart_check.blockSignals(True)
        self.autostart_check.setChecked(enabled)
        self.autostart_check.blockSignals(False)

    def _on_update_available(self, info: object) -> None:
        if isinstance(info, dict) and info.get("tag"):
            tag = str(info["tag"])
            self._zapret_update = tag
            self.update_status_label.setText(f"Доступно обновление zapret {tag}.")
            self.install_update_button.setText(f"Обновить до {tag}")
            self.install_update_button.show()
        else:
            self._zapret_update = None
            self.update_status_label.setText(
                "Обновлений нет — установлена последняя версия."
            )
            self.install_update_button.hide()
        self._refresh_update_button()

    def _on_manager_update(self, info: object) -> None:
        if isinstance(info, dict) and info.get("tag"):
            tag = str(info["tag"])
            self._manager_update = tag
            self.manager_update_button.setText(f"Обновить менеджер до {tag}")
            self.manager_update_button.show()
        else:
            self._manager_update = None
            self.manager_update_button.hide()
        self._refresh_update_button()

    def _refresh_update_button(self) -> None:
        pending = self._manager_update or self._zapret_update
        self.update_button.setText(f"Обновить {pending}" if pending else "Обновить")
        self._style_update_button(bool(pending))

    def _style_update_button(self, pending: bool) -> None:
        if pending:
            self.update_button.setStyleSheet(
                "QPushButton#updateButton {"
                "background:#16a34a; color:#ffffff; border:1px solid #15803d;"
                "border-radius:8px; padding:6px 14px; font-weight:600;"
                "}"
                "QPushButton#updateButton:hover { background:#15803d; }"
            )
        else:
            self.update_button.setStyleSheet(
                "QPushButton#updateButton {"
                "background:#e2e8f0; color:#475569; border:1px solid #cbd5e1;"
                "border-radius:8px; padding:6px 14px; font-weight:600;"
                "}"
                "QPushButton#updateButton:hover { background:#cbd5e1; }"
            )

    def _show_menu(self) -> None:
        menu = QMenu(self)
        current = self.tabs.currentIndex()
        strategies = menu.addAction("Стратегии")
        strategies.setCheckable(True)
        strategies.setChecked(current == 0)
        menu.addSeparator()
        settings = menu.addAction("Настройки")
        settings.setCheckable(True)
        settings.setChecked(current == 2)
        logs = menu.addAction("Логи")
        logs.setCheckable(True)
        logs.setChecked(current == 1)
        booster = menu.addAction("Дополнения (GearUP / Netch / BCU)")
        booster.setCheckable(True)
        booster.setChecked(current == 3)
        diagnostics_action = menu.addAction("Диагностика")
        diagnostics_action.setCheckable(True)
        diagnostics_action.setChecked(current == 4)
        chosen = menu.exec(
            self.menu_button.mapToGlobal(self.menu_button.rect().bottomRight())
        )
        if chosen == strategies:
            self.tabs.setCurrentIndex(0)
        elif chosen == settings:
            self.tabs.setCurrentIndex(2)
        elif chosen == logs:
            self.tabs.setCurrentIndex(1)
        elif chosen == booster:
            self.tabs.setCurrentIndex(3)
        elif chosen == diagnostics_action:
            self.tabs.setCurrentIndex(4)

    def _update_menu_state(self) -> None:
        names = {0: "Стратегии", 1: "Логи", 2: "Настройки", 3: "Дополнения", 4: "Диагностика"}
        current = names.get(self.tabs.currentIndex())
        if current:
            self.menu_button.setToolTip(f"Меню (открыто: {current})")

    def _refresh_sites_menu(self) -> None:
        if not hasattr(self, "sites_menu"):
            return
        self.sites_menu.clear()
        server = self.controller.config.settings.minecraft_server.strip()
        if server:
            state = getattr(self, "_game_server_state", None)
            label = f"Сервер: {server}"
            if isinstance(state, dict) and state.get("address") == server:
                if state.get("ok"):
                    label += f" — доступен ({float(state.get('ms') or 0):.0f} мс)"
                else:
                    label += " — недоступен"
        else:
            label = "Указать сервер Minecraft…"
        server_action = self.sites_menu.addAction(label)
        server_action.setToolTip(
            "TCP-проверка игрового сервера. Нажмите, чтобы изменить адрес."
        )
        server_action.triggered.connect(self._edit_minecraft_server)
        self.sites_menu.addSeparator()

        sites = list(self.controller.config.settings.custom_sites)
        excluded = list(self.controller.config.settings.excluded_sites)
        disabled_probes = set(self.controller.config.settings.no_probe_sites)
        status = self.controller.site_status
        all_sites = [(site, "обход") for site in sites] + [
            (site, "исключён") for site in excluded
        ]
        category_labels = {
            "dns": "DNS",
            "timeout": "таймаут",
            "reset": "сброс соединения",
            "tls": "TLS",
            "refused": "порт закрыт",
            "http": "HTTP 5xx",
            "network": "сеть",
            "other": "ошибка",
        }
        for site, mode_label in all_sites:
            extra = ""
            tooltip = "Добавлен в «Мои адреса»"
            state = status.get(site)
            if site in disabled_probes:
                extra = " — проверка отключена"
                tooltip = "Мониторинг доступности отключён (включить: «Проверка сайтов»)"
            elif isinstance(state, dict):
                if state.get("ok"):
                    extra = f" — доступен ({float(state.get('ms') or 0):.0f} мс)"
                    detail = str(state.get("detail") or "")
                    tooltip = "Доступен" + (f" · {detail}" if detail else "")
                else:
                    category = str(state.get("category") or "")
                    short = category_labels.get(category, "недоступен")
                    extra = f" — недоступен: {short}"
                    detail = str(state.get("detail") or "")
                    tooltip = "Недоступен: " + (detail or short)
            action = self.sites_menu.addAction(f"{site} ({mode_label}){extra}")
            action.setEnabled(False)
            action.setToolTip(tooltip)
        if all_sites:
            self.sites_menu.addSeparator()
            check_action = self.sites_menu.addAction("Проверить сайты")
            check_action.triggered.connect(self.controller.check_sites)
            probe_menu = self.sites_menu.addMenu("Проверка сайтов (вкл/выкл)")
            for site, mode_label in all_sites:
                probe_action = probe_menu.addAction(f"{site} ({mode_label})")
                probe_action.setCheckable(True)
                probe_action.setChecked(site not in disabled_probes)
                probe_action.setToolTip(
                    "Снимите галочку, чтобы не проверять сайт и не писать о его "
                    "недоступности в лог"
                )
                probe_action.toggled.connect(
                    lambda checked, value=site: self.controller.set_site_probe_enabled(
                        value, checked
                    )
                )
            remove_menu = self.sites_menu.addMenu("Удалить сайт…")
            for site, mode_label in all_sites:
                action = remove_menu.addAction(f"{site} ({mode_label})")
                action.triggered.connect(
                    lambda _checked=False, value=site, mode=(
                        "exclude" if mode_label == "исключён" else "bypass"
                    ): self._remove_site(value, mode)
                )
            self.sites_menu.addSeparator()
        add_action = self.sites_menu.addAction("Добавить сайт…")
        add_action.setToolTip("Ссылка или домен; попадёт в список обхода zapret")
        add_action.triggered.connect(self._add_site)
        count = len(sites) + len(excluded)
        self.sites_button.setText(
            f"Мои адреса ({count})" if count else "Мои адреса"
        )

    def _edit_minecraft_server(self) -> None:
        current = self.controller.config.settings.minecraft_server
        text, accepted = QInputDialog.getText(
            self,
            "Сервер Minecraft",
            "Адрес host:port (пусто — отключить проверку):",
            text=current,
        )
        if not accepted:
            return
        ok, result = self.controller.set_minecraft_server(text)
        if not ok:
            QMessageBox.warning(self, "Сервер Minecraft", result)
            return
        self._game_server_state = None
        self._refresh_sites_menu()

    def _on_game_server_status(self, data: object) -> None:
        self._game_server_state = data if isinstance(data, dict) else None
        self._refresh_sites_menu()

    def _add_site(self) -> None:
        text, accepted = QInputDialog.getText(
            self,
            "Добавить сайт",
            "Ссылка или домен. Домен попадёт в список обхода zapret:",
        )
        if not accepted or not text.strip():
            return
        answer = QMessageBox.question(
            self,
            "Режим сайта",
            "Добавить сайт в обход zapret?\n\n"
            "Да — обход (если сайт блокируется).\n"
            "Нет — исключить из обхода (если zapret ломает сайт).",
            QMessageBox.StandardButton.Yes
            | QMessageBox.StandardButton.No
            | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Yes,
        )
        if answer == QMessageBox.StandardButton.Cancel:
            return
        mode = "bypass" if answer == QMessageBox.StandardButton.Yes else "exclude"
        added, result = self.controller.add_custom_site(text, mode)
        if added:
            label = "обход" if mode == "bypass" else "исключение"
            QMessageBox.information(
                self,
                "Сайт добавлен",
                f"Добавлено: {result}\nРежим: {label}. "
                "Стратегия перезапущена.",
            )
            self.controller.check_sites()
        else:
            QMessageBox.information(self, "Сайт не добавлен", result)
        self._refresh_sites_menu()

    def _remove_site(self, site: str, mode: str = "bypass") -> None:
        removed, result = self.controller.remove_custom_site(site, mode)
        if not removed:
            QMessageBox.warning(self, "Удаление сайта", result)
        self._refresh_sites_menu()

    def _refresh_youtube_proxy(self, status: object = None) -> None:
        data = (
            status
            if isinstance(status, dict)
            else self.controller.youtube_proxy_status
        )
        available = bool(data.get("available"))
        enabled = bool(data.get("enabled"))
        proxy_ok = bool(data.get("proxy_ok"))
        port = data.get("port") or ""
        message = str(data.get("message") or "")
        if not available:
            text = (
                "Встроенный WARP-клиент usque не найден. "
                "Переустановите Zapret Manager."
            )
        elif enabled and proxy_ok:
            transport = str(data.get("transport") or "").upper()
            label = f" ({transport})" if transport else ""
            text = (
                f"YouTube идёт через WARP{label} — SOCKS5 127.0.0.1:{port}. "
                "Остальное — напрямую."
            )
        elif enabled:
            text = "WARP включён, но прокси не отвечает — YouTube идёт напрямую."
        else:
            text = "Выключено. YouTube идёт напрямую через zapret."
        if message:
            text += f"\n{message}"
        self.youtube_proxy_status.setText(text)
        self.youtube_proxy_check.blockSignals(True)
        self.youtube_proxy_check.setChecked(enabled)
        self.youtube_proxy_check.blockSignals(False)

    def _on_youtube_proxy_changed(self, status: object) -> None:
        self._refresh_youtube_proxy(status)

    def _on_youtube_proxy_toggled(self, checked: bool) -> None:
        if checked and not self.controller.config.settings.youtube_proxy_notice_accepted:
            answer = QMessageBox.question(
                self,
                "YouTube через WARP",
                "Включить резерв YouTube через Cloudflare WARP?\n\n"
                "Используется встроенный открытый клиент usque (MIT). Только "
                "YouTube-домены пойдут через бесплатный WARP (локальный SOCKS5), "
                "остальное — напрямую. При первом включении будет зарегистрирован "
                "бесплатный WARP-профиль и приняты условия Cloudflare. Скорость "
                "бесплатного WARP обычно до 720p.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                self.youtube_proxy_check.blockSignals(True)
                self.youtube_proxy_check.setChecked(False)
                self.youtube_proxy_check.blockSignals(False)
                return
            self.controller.config.update_settings(
                youtube_proxy_notice_accepted=True
            )
        self.controller.set_youtube_proxy(bool(checked))

    def _refresh_discord(self) -> None:
        executable = discord.find_executable()
        if executable is not None:
            version = discord.installed_version()
            title = "Discord установлен"
            if version:
                title += f" {version}"
            self.discord_status_label.setText(title)
            self.discord_button.setText("Открыть Discord")
        else:
            self.discord_status_label.setText(
                "Не установлен. Скачается официальный установщик (~100 МБ)."
            )
            self.discord_button.setText("Установить Discord")
        self.discord_button.setEnabled(True)

    def _on_discord_changed(self, _installed: bool) -> None:
        self._refresh_discord()

    def _discord_action(self) -> None:
        if discord.is_installed():
            try:
                discord.launch()
            except Exception as exc:  # noqa: BLE001
                QMessageBox.warning(self, "Discord", str(exc))
            return
        self.discord_button.setEnabled(False)
        self.discord_button.setText("Скачивание…")
        self.controller.install_discord()

    def _refresh_gearup(self) -> None:
        executable = gearup.find_executable()
        if executable is not None:
            gearup.apply_dns_overrides()
            version = gearup.installed_version()
            title = "GearUP Booster установлен"
            if version:
                title += f" {version}"
            title += f"\n{executable.parent}"
            try:
                drivers = gearup.network_drivers()
            except Exception:  # noqa: BLE001
                drivers = []
            if drivers:
                names = ", ".join(
                    f"{item['name']} ({'работает' if item['state'] == 'running' else 'установлен'})"
                    for item in drivers
                )
                title += (
                    f"\n⚠ Сетевые драйверы GearUP: {names} — возможен конфликт с zapret; "
                    "если обход сбоит, выключите GearUP."
                )
            else:
                title += (
                    "\nСетевые драйверы GearUP (WFP/LSP/TAP/WinTun): не обнаружены."
                )
            self.gearup_status_label.setText(title)
            self.gearup_button.setText("Открыть GearUP")
        else:
            self.gearup_status_label.setText(
                "Не установлен. Официальный установщик ~34 МБ (GearUP Booster; доступ по "
                "подписке, пробный период зависит от аккаунта и региона)."
            )
            self.gearup_button.setText("Установить GearUP")
        self.gearup_button.setEnabled(True)

    def _on_gearup_changed(self, _installed: bool) -> None:
        self._refresh_gearup()

    def _gearup_action(self) -> None:
        if gearup.is_installed():
            try:
                gearup.launch()
            except Exception as exc:  # noqa: BLE001
                QMessageBox.warning(self, "GearUP Booster", str(exc))
            return
        self.gearup_button.setEnabled(False)
        self.gearup_button.setText("Скачивание…")
        self.controller.install_gearup()

    def _refresh_netch(self) -> None:
        executable = netch.find_executable()
        if executable is not None:
            version = netch.installed_version()
            title = "Netch установлен"
            if version:
                title += f" {version}"
            title += f"\n{executable.parent}"
            self.netch_status_label.setText(title)
            self.netch_button.setText("Открыть Netch")
        else:
            self.netch_status_label.setText(
                "Не установлен. Портативная сборка self-contained ~53 МБ с GitHub (GPL-3.0)."
            )
            self.netch_button.setText("Скачать Netch")
        self.netch_button.setEnabled(True)

    def _on_netch_changed(self, _installed: bool) -> None:
        self._refresh_netch()

    def _netch_action(self) -> None:
        if netch.is_installed():
            try:
                netch.launch()
            except Exception as exc:  # noqa: BLE001
                QMessageBox.warning(self, "Netch", str(exc))
            return
        self.netch_button.setEnabled(False)
        self.netch_button.setText("Скачивание…")
        self.controller.install_netch()

    def _refresh_hosts_status(self, data: object = None) -> None:
        if not isinstance(data, dict):
            data = dict(flowseal_hosts.current_status())
            data["at"] = self.controller.config.last_hosts_update
        if not hasattr(self, "hosts_status_label"):
            return
        entries = int(data.get("entries") or 0)
        when = ""
        raw_at = str(data.get("at") or "")
        if raw_at:
            try:
                when = datetime.fromisoformat(raw_at).strftime("%d.%m.%Y %H:%M")
            except ValueError:
                when = raw_at
        if entries:
            text = (
                f"В hosts: {entries} записей (Telegram — {int(data.get('telegram') or 0)}, "
                f"Discord — {int(data.get('discord') or 0)}). "
                f"Последнее обновление: {when or '—'}."
            )
        else:
            text = (
                "Блок Telegram/Discord в hosts не найден — "
                "нажмите «Обновить hosts сейчас»."
            )
        error = str(data.get("error") or "")
        if error:
            text += f"\nПоследняя попытка не удалась: {error}"
        self.hosts_status_label.setText(text)

    def _on_hosts_sync_finished(self, data: object) -> None:
        self.hosts_update_button.setEnabled(True)
        self.hosts_update_button.setText("Обновить hosts сейчас")
        self._refresh_hosts_status(data)

    def _hosts_update_action(self) -> None:
        self.hosts_update_button.setEnabled(False)
        self.hosts_update_button.setText("Обновление…")
        self.controller.update_hosts(True)

    def _refresh_ipset_status(self, data: object = None) -> None:
        if not isinstance(data, dict):
            data = dict(ipset_sync.current_status(self.controller.root))
            data["at"] = self.controller.config.last_ipset_update
        if not hasattr(self, "ipset_status_label"):
            return
        mode = str(data.get("mode") or "none")
        entries = int(data.get("entries") or 0)
        backup_entries = int(data.get("backup_entries") or 0)
        when = ""
        raw_at = str(data.get("at") or "")
        if raw_at:
            try:
                when = datetime.fromisoformat(raw_at).strftime("%d.%m.%Y %H:%M")
            except ValueError:
                when = raw_at
        mode_labels = {
            "loaded": "loaded (полный список применяется)",
            "none": "none (заглушка, обход по IPSet выключен)",
            "any": "any (фильтр по любым IP)",
        }
        mode_text = mode_labels.get(mode, mode)
        if mode == "loaded":
            text = f"Режим: {mode_text} · подсетей: {entries}."
        else:
            text = (
                f"Режим: {mode_text} · в ipset-all.txt подсетей: {entries}"
                + (f", в .backup: {backup_entries}" if backup_entries else ".")
            )
        text += f" Последнее обновление: {when or '—'}."
        error = str(data.get("error") or "")
        if error:
            text += f"\nПоследняя попытка не удалась: {error}"
        self.ipset_status_label.setText(text)

    def _on_ipset_sync_finished(self, data: object) -> None:
        self.ipset_update_button.setEnabled(True)
        self.ipset_update_button.setText("Обновить IPSet сейчас")
        self._refresh_ipset_status(data)

    def _ipset_update_action(self) -> None:
        self.ipset_update_button.setEnabled(False)
        self.ipset_update_button.setText("Обновление…")
        self.controller.update_ipset(True)

    def open_booster(self) -> None:
        self.tabs.setCurrentIndex(3)

    def _refresh_bcu(self) -> None:
        executable = bcu.find_executable()
        if executable is not None:
            version = bcu.installed_version()
            title = "Bulk Crap Uninstaller установлен"
            if version:
                title += f" {version}"
            title += f"\n{executable.parent}"
            self.bcu_status_label.setText(title)
            self.bcu_button.setText("Открыть BCU")
            tag = self.controller.bcu_update_tag
            if tag:
                self.bcu_update_button.setText(f"Обновить до {tag}")
                self.bcu_update_button.show()
            else:
                self.bcu_update_button.hide()
            self.bcu_remove_button.show()
        else:
            self.bcu_status_label.setText(
                "Не установлен. Портативная версия ~80 МБ, без .NET и установки."
            )
            self.bcu_button.setText("Скачать BCU")
            self.bcu_update_button.hide()
            self.bcu_remove_button.hide()
        self.bcu_button.setEnabled(True)

    def _on_bcu_changed(self, _installed: bool) -> None:
        self._refresh_bcu()

    def _on_bcu_update(self, tag: object) -> None:
        self.controller.bcu_update_tag = str(tag or "")
        self._refresh_bcu()

    def _on_download_progress(self, data: object) -> None:
        if not isinstance(data, dict):
            return
        kind = data.get("kind")
        if kind == "discord":
            progress = self.discord_progress
            cancel = self.discord_cancel_button
            button = self.discord_button
        elif kind == "bcu":
            progress = self.bcu_progress
            cancel = self.bcu_cancel_button
            button = self.bcu_button
        elif kind == "gearup":
            progress = self.gearup_progress
            cancel = self.gearup_cancel_button
            button = self.gearup_button
        elif kind == "netch":
            progress = self.netch_progress
            cancel = self.netch_cancel_button
            button = self.netch_button
        else:
            return
        if data.get("done"):
            progress.hide()
            cancel.hide()
            button.setEnabled(True)
            return
        total = int(data.get("total") or 0)
        received = int(data.get("received") or 0)
        if total > 0:
            progress.setRange(0, 100)
            progress.setValue(min(100, int(received * 100 / total)))
        else:
            progress.setRange(0, 0)
        progress.show()
        cancel.show()

    def _remove_bcu(self) -> None:
        answer = QMessageBox.question(
            self,
            "Удалить BCU",
            "Удалить Bulk Crap Uninstaller и его настройки?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.controller.remove_bcu()

    def _show_addon_catalog(self) -> None:
        lines = [
            "Discord — официальный клиент, установка в один клик",
            "  статус: " + ("установлен" if discord.is_installed() else "не установлен"),
            "",
            "Bulk Crap Uninstaller — пакетное удаление программ",
            "  статус: " + ("установлен" if bcu.is_installed() else "не установлен"),
            "",
            "GearUP Booster — официальный игровой ускоритель (закрытый, бесплатная проба)",
            "  статус: " + ("установлен" if gearup.is_installed() else "не установлен"),
            "",
            "Netch — открытый игровой прокси-клиент с GitHub (GPL-3.0)",
            "  статус: " + ("установлен" if netch.is_installed() else "не установлен"),
            "",
            "Установка и запуск GearUP Booster и Netch — во вкладке «Бустер» (кнопка "
            "«Игровой бустер (GearUP / Netch)…» в боковой панели или меню ☰).",
        ]
        QMessageBox.information(self, "Каталог дополнений", "\n".join(lines))

    def _bcu_action(self) -> None:
        if bcu.is_installed():
            try:
                bcu.launch()
            except Exception as exc:  # noqa: BLE001
                QMessageBox.warning(self, "Bulk Crap Uninstaller", str(exc))
            return
        self.bcu_button.setEnabled(False)
        self.bcu_button.setText("Скачивание…")
        self.controller.install_bcu()

    def open_bcu(self) -> None:
        if bcu.is_installed():
            self._bcu_action()
            return
        self.tabs.setCurrentIndex(0)
        QMessageBox.information(
            self,
            "Bulk Crap Uninstaller",
            "Дополнение не установлено. Нажмите «Скачать BCU» на главной.",
        )

    def _on_zapret_version(self, version: str) -> None:
        self.zapret_version_label.setText(
            f"Установленная версия zapret: {version or 'неизвестно'}"
        )

    def _restore_zapret(self) -> None:
        backups = self.controller.list_backups()
        if not backups:
            QMessageBox.information(
                self, "Откат zapret", "Резервных копий пока нет."
            )
            return
        from datetime import datetime

        labels = [
            f"{path.name}  ({datetime.fromtimestamp(path.stat().st_mtime):%d.%m %H:%M})"
            for path in backups
        ]
        selected, accepted = QInputDialog.getItem(
            self,
            "Резервные копии zapret",
            "Выберите копию:",
            labels,
            0,
            False,
        )
        if not accepted:
            return
        chosen = backups[labels.index(selected)]
        answer = QMessageBox.question(
            self,
            "Откат zapret",
            f"Восстановить резервную копию «{chosen.name}»?\n"
            "Текущие файлы zapret будут заменены.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.controller.restore_backup_path(chosen)

    def _save_telegram_proxy(self) -> None:
        value = self.telegram_proxy_edit.text().strip()
        if value == self.controller.config.telegram_proxy:
            return
        self.controller.config.telegram_proxy = value
        self.controller.log_message(
            "INFO" if value else "WARN",
            "Прокси Telegram сохранён" if value else "Прокси Telegram очищен",
        )

    def _open_telegram_proxy(self) -> None:
        text = self.telegram_proxy_edit.text()
        self.controller.config.telegram_proxy = text
        link = telegram.parse_proxy(text)
        if link is None:
            self._on_telegram_status(
                "error",
                "Не удалось разобрать ссылку. Пример: "
                "tg://proxy?server=HOST&port=443&secret=SECRET",
            )
            return
        if QDesktopServices.openUrl(QUrl(link.url)):
            self._on_telegram_status(
                "info", "Открываю Telegram — подтвердите включение прокси в диалоге."
            )
        else:
            self._on_telegram_status(
                "error", "Не удалось открыть Telegram — проверьте, установлен ли клиент."
            )

    def _on_telegram_status(self, level: str, message: str) -> None:
        color = "#b91c1c" if level == "error" else "#15803d"
        self.telegram_status_label.setStyleSheet(f"color: {color};")
        self.telegram_status_label.setText(message)

    def focus_telegram(self) -> None:
        self.tabs.setCurrentIndex(2)
        self.settings_scroll.ensureWidgetVisible(self.telegram_box)
        self.telegram_proxy_edit.setFocus()

    def _update_services(self, groups: object) -> None:
        data = groups if isinstance(groups, dict) else {}
        styles = {
            "healthy": ("#22c55e", "#f0fdf4", "работает"),
            "degraded": ("#eab308", "#fefce8", "работает частично"),
            "failed": ("#ef4444", "#fef2f2", "недоступен"),
            "unknown": ("#cbd5e1", "#f8fafc", "нет данных"),
            "checking": ("#3b82f6", "#eff6ff", "проверка…"),
        }
        for key, label in self.service_labels.items():
            entry = data.get(key)
            state = None
            detail = "нет данных"
            if isinstance(entry, dict):
                state = str(entry.get("state") or "unknown")
                detail = str(entry.get("detail") or "")
                comps = entry.get("components") or {}
                if isinstance(comps, dict) and comps:
                    parts = []
                    for name, comp in comps.items():
                        if isinstance(comp, dict):
                            parts.append(
                                f"{name}: {comp.get('state')}"
                                + (f" ({comp.get('detail')})" if comp.get("detail") else "")
                            )
                    if parts:
                        detail = detail + "\n" + "\n".join(parts)
            elif isinstance(entry, bool):
                state = "healthy" if entry else "failed"
            elif entry is None:
                state = "unknown"
            border, background, text = styles.get(state or "unknown", styles["unknown"])
            label.setStyleSheet(
                f"background:{background}; border:3px solid {border}; border-radius:23px;"
            )
            label.setPixmap(
                brand_icons.service_pixmap(
                    key, 26, False if state in ("failed", "unknown") else None
                )
            )
            title = self._service_titles.get(key, key)
            label.setToolTip(f"{title}: {text}\n{detail}")

    def start_full_benchmark(self) -> None:
        answer = QMessageBox.question(
            self,
            "Полный перебор",
            "Полный перебор перезапустит winws.exe для каждой стратегии "
            "и может прервать соединение на несколько минут.\nПродолжить?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.controller.benchmark(quick=False)

    def _update_status(self, status: str, detail: str) -> None:
        self.status_label.setText(STATUS_LABELS.get(status, status))
        self.detail_label.setText(detail)
        self.status_dot.setPixmap(icons.status_icon(status).pixmap(20, 20))
        busy = status in ("testing", "starting", "reconnecting")
        self.bench_button.setEnabled(not busy)
        self.reconnect_button.setEnabled(not busy)
        self.cancel_button.setVisible(status == "testing")
        if not busy:
            self.progress.hide()
        # Инлайн-стиль надёжнее QSS-селектора по свойству при смене состояния.
        if status == STATUS_ACTIVE:
            color = "#15803d"
        elif status in (STATUS_ERROR, STATUS_NO_INTERNET):
            color = "#b91c1c"
        else:
            color = "#b45309"
        self.status_label.setStyleSheet(f"color: {color};")

    def _update_strategy(self, name: str) -> None:
        self.strategy_label.setText(name or "—")
        self._refresh_table()

    def _on_progress(self, done: int, total: int, name: str) -> None:
        if total <= 0 or done >= total:
            self.progress.hide()
            return
        self.progress.show()
        self.progress.setRange(0, total)
        self.progress.setValue(done)
        self.progress.setFormat(f"%v / %m — {name}")

    def _append_log(self, level: str, line: str) -> None:
        self._log_lines.append((level, line))
        if len(self._log_lines) > 5000:
            del self._log_lines[: len(self._log_lines) - 5000]
        if not self._log_matches(level, line):
            return
        color = LOG_COLORS.get(level, "#111827")
        escaped = html.escape(line)
        self.log_view.appendHtml(f'<span style="color:{color}">{escaped}</span>')
        bar = self.log_view.verticalScrollBar()
        if bar.value() >= bar.maximum() - 4:
            bar.setValue(bar.maximum())

    def _log_matches(self, level: str, line: str) -> bool:
        selected = self.log_level.currentText() if hasattr(self, "log_level") else "Все"
        if selected != "Все" and level != selected:
            return False
        group = self.log_group.currentText() if hasattr(self, "log_group") else "Все"
        lowered = line.casefold()
        if group == "Ошибки":
            if level not in ("WARN", "ERROR"):
                return False
        elif group != "Все":
            needles = {
                "winws": ("winws",),
                "Telegram": ("telegram",),
                "YouTube": ("youtube", "ytimg", "googlevideo"),
                "Discord": ("discord",),
                "Обновления": ("обнов", "update", "загруз", "релиз"),
            }.get(group, ())
            if not any(needle in lowered for needle in needles):
                return False
        query = self.log_search.text().strip().casefold() if hasattr(self, "log_search") else ""
        return not query or query in lowered

    def _load_log_settings(self) -> None:
        settings = self.controller.config.settings
        widgets = (
            self.log_record_level,
            self.log_keep_spin,
            self.log_max_spin,
            self.log_total_spin,
            self.log_archive_check,
        )
        for widget in widgets:
            widget.blockSignals(True)
        try:
            self.log_record_level.setCurrentText(settings.log_level)
            self.log_keep_spin.setValue(settings.log_keep_days)
            self.log_max_spin.setValue(settings.log_max_mb)
            self.log_total_spin.setValue(settings.log_total_mb)
            self.log_archive_check.setChecked(settings.log_archive)
        finally:
            for widget in widgets:
                widget.blockSignals(False)
        self._update_log_usage()

    def _update_log_usage(self) -> None:
        if not hasattr(self, "log_usage"):
            return
        size, count = directory_size(paths.logs_dir())
        self.log_usage.setText(
            f"Занято: {size / (1024 * 1024):.1f} МБ · файлов: {count}"
        )

    def _apply_log_settings(self, *_args) -> None:
        if not hasattr(self, "log_keep_spin"):
            return
        self.controller.update_settings(
            log_level=self.log_record_level.currentText(),
            log_keep_days=self.log_keep_spin.value(),
            log_max_mb=self.log_max_spin.value(),
            log_total_mb=self.log_total_spin.value(),
            log_archive=self.log_archive_check.isChecked(),
        )
        self._update_log_usage()

    def _load_today_log(self) -> None:
        from datetime import datetime

        path = paths.logs_dir() / f"app-{datetime.now():%Y-%m-%d}.log"
        if not path.is_file():
            QMessageBox.information(self, "Логи", "Файл за сегодня ещё не создан.")
            return
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError as exc:
            QMessageBox.warning(self, "Логи", str(exc))
            return
        parsed: list[tuple[str, str]] = []
        for line in lines:
            match = re.match(r"^\[([0-9:]+)\]\s+([A-Z]+)\s+(.*)$", line)
            if match:
                parsed.append((match.group(2), f"[{match.group(1)}] {match.group(2)}  {match.group(3)}"))
            elif line.strip():
                parsed.append(("INFO", line))
        self._log_lines = parsed[-5000:]
        self._render_logs()
        self.controller.log_message("INFO", f"Загружен лог: {path.name}")

    def _collect_diagnostics(self) -> None:
        from datetime import datetime

        default = f"ZapretManager-diag-{datetime.now():%Y%m%d-%H%M}.zip"
        path, _ = QFileDialog.getSaveFileName(
            self, "Собрать диагностику", default, "ZIP (*.zip)"
        )
        if not path:
            return
        self.controller.export_diagnostics(Path(path))

    def _render_logs(self, *_args) -> None:
        if not hasattr(self, "log_view"):
            return
        self.log_view.clear()
        for level, line in self._log_lines:
            if not self._log_matches(level, line):
                continue
            color = LOG_COLORS.get(level, "#111827")
            self.log_view.appendHtml(
                f'<span style="color:{color}">{html.escape(line)}</span>'
            )
        self.log_view.verticalScrollBar().setValue(
            self.log_view.verticalScrollBar().maximum()
        )

    def _clear_logs(self) -> None:
        self._log_lines.clear()
        self.log_view.clear()

    def _export_logs(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Экспорт логов", "zapret-manager.log", "LOG (*.log);;TXT (*.txt)"
        )
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("\n".join(line for _level, line in self._log_lines))
            self.controller.log_message("INFO", f"Логи экспортированы: {path}")
        except OSError as exc:
            QMessageBox.warning(self, "Экспорт логов", str(exc))

    # ------------------------------------------------------------------ table
    def _refresh_table(self) -> None:
        rows = self.controller.ratings_view()
        current = self.controller.current_name
        self.table.setSortingEnabled(False)
        self.table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            strategy = next(
                (item for item in self.controller.strategies if item.key == row.key),
                None,
            )
            invalid = strategy is not None and not strategy.valid
            if invalid:
                status_text = "Невалидна"
            elif row.ok:
                status_text = "Рабочая"
            elif row.tested_at:
                status_text = "Сбой"
            else:
                status_text = "Не проверена"

            values = [
                row.name,
                status_text,
                f"{int(round(row.success_rate * 100))}%" if row.success_rate is not None else "—",
                f"{row.avg_ms} мс" if row.avg_ms is not None else "—",
                str(row.score) if row.score is not None else "—",
                row.tested_at.replace("T", " ")[:16] if row.tested_at else "—",
            ]
            for column, text in enumerate(values):
                if column == 2:
                    item = _NumericItem(text, float(row.success_rate or 0.0))
                elif column == 3:
                    item = _NumericItem(text, float(row.avg_ms or 10**9))
                elif column == 4:
                    item = _NumericItem(text, float(row.score or 0.0))
                else:
                    item = QTableWidgetItem(text)
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, row.key)
                    if invalid and strategy is not None:
                        item.setToolTip(
                            "Невалидна: " + "; ".join(strategy.validation_errors)
                        )
                    elif row.error:
                        item.setToolTip(row.error)
                if column in (2, 3, 4, 5):
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if invalid:
                    item.setForeground(QColor("#b91c1c"))
                elif row.name == current:
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
                    item.setBackground(QColor("#dcfce7"))
                elif row.ok:
                    item.setForeground(QColor("#15803d"))
                elif row.tested_at:
                    item.setForeground(QColor("#b91c1c"))
                self.table.setItem(index, column, item)
        if self._sort_column is not None:
            self.table.setSortingEnabled(True)
            self.table.sortItems(self._sort_column, self._sort_order)
        else:
            self.table.setSortingEnabled(False)
        self._filter_table()

    def _filter_table(self) -> None:
        query = self.search_edit.text().strip().casefold()
        for row in range(self.table.rowCount()):
            name_item = self.table.item(row, 0)
            status_item = self.table.item(row, 1)
            name = name_item.text() if name_item else ""
            status = status_item.text() if status_item else ""
            error = name_item.toolTip() if name_item else ""
            haystack = f"{name} {status} {error}".casefold()
            self.table.setRowHidden(row, bool(query) and query not in haystack)

    def _table_menu(self, position) -> None:
        row = self.table.rowAt(position.y())
        if row < 0:
            return
        self.table.selectRow(row)
        name_item = self.table.item(row, 0)
        if name_item is None:
            return
        error = name_item.toolTip()
        menu = QMenu(self)
        apply_action = menu.addAction("Применить стратегию")
        details_action = menu.addAction("Детали…")
        error_action = menu.addAction("Показать ошибку")
        error_action.setEnabled(bool(error))
        copy_action = menu.addAction("Скопировать имя")
        chosen = menu.exec(self.table.viewport().mapToGlobal(position))
        if chosen == apply_action:
            self._apply_selected()
        elif chosen == details_action:
            key = name_item.data(Qt.ItemDataRole.UserRole)
            if key:
                self._show_details(str(key))
        elif chosen == error_action:
            QMessageBox.information(self, "Ошибка стратегии", error or "Ошибок нет")
        elif chosen == copy_action:
            QApplication.clipboard().setText(name_item.text())

    def _selection_changed(self) -> None:
        self.apply_button.setEnabled(bool(self.table.selectedItems()))

    def _on_header_clicked(self, column: int) -> None:
        header = self.table.horizontalHeader()
        if not self.table.isSortingEnabled():
            self._sort_column = column
            self._sort_order = Qt.SortOrder.AscendingOrder
            self.table.setSortingEnabled(True)
            self.table.sortItems(column, self._sort_order)
        else:
            self._sort_column = column
            self._sort_order = header.sortIndicatorOrder()

    def _export_csv(self) -> None:
        from datetime import datetime

        default = f"zapret-strategies-{datetime.now():%Y%m%d-%H%M}.csv"
        path, _ = QFileDialog.getSaveFileName(
            self, "Экспорт стратегий", default, "CSV (*.csv)"
        )
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8-sig", newline="") as handle:
                writer = csv.writer(handle, delimiter=";")
                writer.writerow(
                    ["Стратегия", "Статус", "Успех", "Задержка", "Оценка", "Проверена", "Ошибка"]
                )
                for row in self.controller.ratings_view():
                    if row.ok:
                        status = "Рабочая"
                    elif row.tested_at:
                        status = "Сбой"
                    else:
                        status = "Не проверена"
                    writer.writerow(
                        [
                            row.name,
                            status,
                            f"{row.success_rate:.2f}" if row.success_rate is not None else "",
                            row.avg_ms or "",
                            row.score or "",
                            row.tested_at or "",
                            row.error or "",
                        ]
                    )
        except OSError as exc:
            QMessageBox.warning(self, "Экспорт CSV", str(exc))
            return
        self.controller.log_message("INFO", f"Стратегии экспортированы: {path}")

    def _strategy_log_path(self, key: str) -> Path | None:
        strategy = self.controller._strategy_by_key(key)
        if strategy is None:
            return None
        current = self.controller.winws.last_log_path
        if current and current.is_file() and strategy.name.replace(" ", "_")[:40] in current.name:
            return current
        safe = "".join(
            ch if ch.isalnum() or ch in "-_" else "_" for ch in strategy.name
        )[:40]
        try:
            files = sorted(
                paths.logs_dir().glob(f"winws-*-{safe}*.log"),
                key=lambda item: item.stat().st_mtime,
                reverse=True,
            )
        except OSError:
            return None
        return files[0] if files else None

    def _show_details(self, key: str) -> None:
        strategy = self.controller._strategy_by_key(key)
        if strategy is None:
            return
        rating = self.controller.config.ratings.get(key, {})
        log_path = self._strategy_log_path(key)
        lines = [
            f"Стратегия: {strategy.name}",
            f"Файл: {strategy.filename}",
            f"Запуск: {strategy.exe_name}",
            f"Валидна: {'да' if strategy.valid else 'нет'}",
        ]
        if strategy.validation_errors:
            lines.append("Ошибки: " + "; ".join(strategy.validation_errors))
        if strategy.warnings:
            lines.append("Предупреждения: " + "; ".join(strategy.warnings))
        if rating:
            lines.append(
                f"Последняя проверка: {rating.get('tested_at', '—')}, "
                f"успех {rating.get('success_rate', '—')}"
            )
            if rating.get("error"):
                lines.append("Ошибка: " + str(rating["error"]))
        lines.append("")
        lines.append("Аргументы:")
        lines.append(" ".join(strategy.args))
        if log_path:
            lines.append("")
            lines.append("Лог winws: " + str(log_path))

        dialog = QDialog(self)
        dialog.setWindowTitle(f"Детали: {strategy.name}")
        dialog.resize(760, 480)
        layout = QVBoxLayout(dialog)
        text = QPlainTextEdit()
        text.setReadOnly(True)
        text.setPlainText("\n".join(lines))
        layout.addWidget(text, 1)
        buttons = QHBoxLayout()
        copy_button = QPushButton("Скопировать команду")
        open_button = QPushButton("Открыть лог")
        open_button.setEnabled(log_path is not None)
        close_button = QPushButton("Закрыть")
        buttons.addWidget(copy_button)
        buttons.addWidget(open_button)
        buttons.addStretch(1)
        buttons.addWidget(close_button)
        layout.addLayout(buttons)
        copy_button.clicked.connect(
            lambda: QApplication.clipboard().setText(" ".join(strategy.args))
        )
        if log_path is not None:
            open_button.clicked.connect(
                lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(log_path)))
            )
        close_button.clicked.connect(dialog.accept)
        dialog.exec()

    def _selected_key(self) -> str | None:
        items = self.table.selectedItems()
        if not items:
            return None
        first = self.table.item(items[0].row(), 0)
        return first.data(Qt.ItemDataRole.UserRole) if first else None

    def _apply_selected(self) -> None:
        key = self._selected_key()
        if key:
            self.controller.switch_to(key)

    # ------------------------------------------------------------------- path
    def _update_root_label(self) -> None:
        self.path_edit.setText(str(self.controller.root) if self.controller.root else "не найдена")

    def _choose_root(self) -> None:
        start = str(self.controller.root or paths.app_dir())
        selected = QFileDialog.getExistingDirectory(
            self, "Выберите папку zapret-discord-youtube", start
        )
        if not selected:
            return
        ok, message = self.controller.set_root(selected)
        if not ok:
            QMessageBox.warning(self, "Папка zapret", message)
            return
        self.path_edit.setText(message)
        self._refresh_table()

    def prompt_for_root(self) -> None:
        answer = QMessageBox.question(
            self,
            "Папка zapret не найдена",
            "Не удалось автоматически найти папку zapret-discord-youtube.\n"
            "Указать её вручную?",
        )
        if answer == QMessageBox.StandardButton.Yes:
            self._choose_root()
        else:
            self.controller.rescan()

    def _open_root(self) -> None:
        if self.controller.root:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.controller.root)))

    def _open_logs_folder(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(paths.logs_dir())))

    # ----------------------------------------------------------------- window
    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().resizeEvent(event)
        if hasattr(self, "sidebar"):
            self.sidebar.setFixedWidth(280 if self.width() < 1080 else 330)

    def allow_close(self) -> None:
        self._allow_close = True

    def closeEvent(self, event) -> None:  # noqa: N802 — Qt API
        if self._allow_close:
            event.accept()
            return
        event.ignore()
        self.hide()
        if not self._tray_hint_shown:
            self._tray_hint_shown = True
            self.controller.log_message("INFO", "Окно скрыто в трей")
            self.controller.notify.emit(
                "info", "Zapret Manager", "Приложение свёрнуто в системный трей"
            )
