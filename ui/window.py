"""Главное окно: статус, таблица стратегий, логи и настройки."""

from __future__ import annotations

import html
from pathlib import Path

from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtGui import QColor, QDesktopServices, QFont, QIcon
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from core import paths, telegram
from core.controller import (
    STATUS_ACTIVE,
    STATUS_ERROR,
    STATUS_LABELS,
    STATUS_NO_INTERNET,
    Controller,
)
from core.version import APP_NAME, APP_VERSION
from . import icons
from .toggle import ToggleSwitch

LOG_COLORS = {
    "ERROR": "#f87171",
    "WARN": "#fbbf24",
    "DEBUG": "#94a3b8",
    "INFO": "#e2e8f0",
}


class MainWindow(QMainWindow):
    def __init__(self, controller: Controller, tray_icon: QIcon) -> None:
        super().__init__()
        self.controller = controller
        self._allow_close = False
        self._tray_hint_shown = False

        self.setWindowTitle(f"{APP_NAME} {APP_VERSION} — обход DPI")
        self.setWindowIcon(tray_icon)
        self.resize(980, 690)
        self.setMinimumSize(820, 560)

        self._build_ui()
        self._connect_signals()
        self._load_settings()
        self._update_root_label()
        self._update_status(controller.status, controller.status_detail)
        self._update_strategy(controller.current_name)
        self._refresh_table()

    # -------------------------------------------------------------------- ui
    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root_layout = QVBoxLayout(central)
        root_layout.setContentsMargins(18, 16, 18, 12)
        root_layout.setSpacing(12)

        # --- карточка статуса
        card = QFrame()
        card.setObjectName("statusCard")
        card_layout = QHBoxLayout(card)
        card_layout.setContentsMargins(18, 14, 18, 14)
        card_layout.setSpacing(14)

        self.status_dot = QLabel()
        self.status_dot.setFixedSize(20, 20)

        text_layout = QVBoxLayout()
        text_layout.setSpacing(2)
        self.status_label = QLabel("Остановлено")
        self.status_label.setObjectName("statusTitle")
        self.detail_label = QLabel("Приложение запущено")
        self.detail_label.setObjectName("statusDetail")
        self.detail_label.setWordWrap(True)
        text_layout.addWidget(self.status_label)
        text_layout.addWidget(self.detail_label)

        strategy_layout = QVBoxLayout()
        strategy_layout.setSpacing(2)
        caption = QLabel("ТЕКУЩАЯ СТРАТЕГИЯ")
        caption.setObjectName("caption")
        self.strategy_label = QLabel("—")
        self.strategy_label.setObjectName("strategyName")
        self.strategy_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        strategy_layout.addWidget(caption)
        strategy_layout.addWidget(self.strategy_label)

        card_layout.addWidget(self.status_dot)
        card_layout.addLayout(text_layout, 1)
        card_layout.addLayout(strategy_layout, 0)

        root_layout.addWidget(card)

        # --- кнопки
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.bench_button = QPushButton("Найти лучшую стратегию")
        self.bench_button.setObjectName("primary")
        self.bench_button.setToolTip("Полный перебор всех general*.bat с выбором лучшей")
        self.reconnect_button = QPushButton("Переподключить")
        self.stop_button = QPushButton("Остановить обход")
        self.rescan_button = QPushButton("Обновить список")
        for button in (
            self.bench_button,
            self.reconnect_button,
            self.stop_button,
            self.rescan_button,
        ):
            buttons.addWidget(button)
        buttons.addStretch(1)
        root_layout.addLayout(buttons)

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
        options_row.addStretch(1)
        root_layout.addLayout(options_row)

        option_hint = QLabel(
            "Ускоряет YouTube при просадках: переходит с QUIC на TCP. "
            "После включения необходимо перезагрузить браузер."
        )
        option_hint.setObjectName("footer")
        option_hint.setWordWrap(True)
        root_layout.addWidget(option_hint)

        self.progress = QProgressBar()
        self.progress.setTextVisible(True)
        self.progress.setFixedHeight(16)
        self.progress.setRange(0, 1)
        self.progress.setValue(0)
        self.progress.hide()
        root_layout.addWidget(self.progress)

        # --- вкладки
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_strategies_tab(), "Стратегии")
        self.tabs.addTab(self._build_logs_tab(), "Логи")
        self.tabs.addTab(self._build_settings_tab(), "Настройки")
        root_layout.addWidget(self.tabs, 1)

        footer = QLabel(
            "Приложение работает в системном трее. Закрытие окна не останавливает обход."
        )
        footer.setObjectName("footer")
        footer.setWordWrap(True)
        root_layout.addWidget(footer)

    def _build_strategies_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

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
        layout.addWidget(self.table, 1)

        row = QHBoxLayout()
        self.apply_button = QPushButton("Применить выбранную стратегию")
        self.apply_button.setEnabled(False)
        hint = QLabel("Двойной клик по строке тоже применяет стратегию")
        hint.setObjectName("footer")
        row.addWidget(self.apply_button)
        row.addWidget(hint)
        row.addStretch(1)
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
        top.addWidget(open_logs)
        top.addWidget(clear_button)
        top.addStretch(1)
        layout.addLayout(top)

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(5000)
        self.log_view.setObjectName("logView")
        font = QFont("Consolas", 9)
        font.setStyleHint(QFont.StyleHint.Monospace)
        self.log_view.setFont(font)
        layout.addWidget(self.log_view, 1)

        open_logs.clicked.connect(self._open_logs_folder)
        clear_button.clicked.connect(self.log_view.clear)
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
        updates_row.addWidget(self.check_updates_button)
        updates_row.addWidget(self.install_update_button)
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
            "Провайдер блокирует IP Telegram — обход DPI здесь не помогает. "
            "Вставьте ссылку MTProto- или SOCKS5-прокси (tg://… или host:port:secret), "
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
        self.telegram_proxy_edit.editingFinished.connect(self._save_telegram_proxy)
        self.telegram_check_button.clicked.connect(
            lambda: self.controller.check_telegram_proxy(
                self.telegram_proxy_edit.text()
            )
        )
        self.telegram_open_button.clicked.connect(self._open_telegram_proxy)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(content)
        self.settings_scroll = scroll
        return scroll

    # --------------------------------------------------------------- signals
    def _connect_signals(self) -> None:
        self.bench_button.clicked.connect(self.controller.benchmark)
        self.reconnect_button.clicked.connect(self.controller.reconnect)
        self.stop_button.clicked.connect(self.controller.stop_bypass)
        self.rescan_button.clicked.connect(self.controller.rescan)
        self.apply_button.clicked.connect(self._apply_selected)
        self.table.itemSelectionChanged.connect(self._selection_changed)
        self.table.itemDoubleClicked.connect(lambda _item: self._apply_selected())

        self.controller.log_line.connect(self._append_log)
        self.controller.status_changed.connect(self._update_status)
        self.controller.strategy_changed.connect(self._update_strategy)
        self.controller.strategies_changed.connect(lambda _items: self._refresh_table())
        self.controller.ratings_changed.connect(lambda _rows: self._refresh_table())
        self.controller.progress.connect(self._on_progress)
        self.controller.autostart_changed.connect(self._on_autostart_state)

        self.quick_check.toggled.connect(self._apply_settings)
        self.watchdog_check.toggled.connect(self._apply_settings)
        self.interval_spin.valueChanged.connect(self._apply_settings)
        self.fail_spin.valueChanged.connect(self._apply_settings)
        self.timeout_spin.valueChanged.connect(self._apply_settings)
        self.wait_spin.valueChanged.connect(self._apply_settings)
        self.rate_spin.valueChanged.connect(self._apply_settings)
        self.minimized_check.toggled.connect(self._apply_settings)
        self.extra_check.toggled.connect(self._apply_settings)
        self.ipset_check.toggled.connect(self._apply_settings)
        self.force_tcp_switch.toggled.connect(self._update_force_tcp_state)
        self.force_tcp_switch.toggled.connect(self._apply_settings)
        self.auto_update_check.toggled.connect(self._apply_settings)
        self.autostart_check.toggled.connect(self._on_autostart_toggled)

        self.controller.update_available.connect(self._on_update_available)
        self.controller.zapret_version_changed.connect(self._on_zapret_version)
        self.controller.telegram_status.connect(self._on_telegram_status)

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
            self.auto_update_check,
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
            self.auto_update_check.setChecked(settings.auto_update)
        finally:
            for widget in widgets:
                widget.blockSignals(False)
        self.config_label.setText(
            f"config.json: {self.controller.config.path}\nЛоги: {paths.logs_dir()}"
        )

    def _update_force_tcp_state(self, checked: bool) -> None:
        self.force_tcp_state.setText("ON" if checked else "OFF")
        color = "#15803d" if checked else "#64748b"
        self.force_tcp_state.setStyleSheet(f"color: {color};")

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
            auto_update=self.auto_update_check.isChecked(),
        )
        self._load_settings()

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
            self.update_status_label.setText(f"Доступно обновление zapret {tag}.")
            self.install_update_button.setText(f"Обновить до {tag}")
            self.install_update_button.show()
        else:
            self.update_status_label.setText(
                "Обновлений нет — установлена последняя версия."
            )
            self.install_update_button.hide()

    def _on_zapret_version(self, version: str) -> None:
        self.zapret_version_label.setText(
            f"Установленная версия zapret: {version or 'неизвестно'}"
        )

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

    def _update_status(self, status: str, detail: str) -> None:
        self.status_label.setText(STATUS_LABELS.get(status, status))
        self.detail_label.setText(detail)
        self.status_dot.setPixmap(icons.status_icon(status).pixmap(20, 20))
        busy = status in ("testing", "starting", "reconnecting")
        self.bench_button.setEnabled(not busy)
        self.reconnect_button.setEnabled(not busy)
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
        color = LOG_COLORS.get(level, "#111827")
        escaped = html.escape(line)
        self.log_view.appendHtml(f'<span style="color:{color}">{escaped}</span>')
        bar = self.log_view.verticalScrollBar()
        if bar.value() >= bar.maximum() - 4:
            bar.setValue(bar.maximum())

    # ------------------------------------------------------------------ table
    def _refresh_table(self) -> None:
        rows = self.controller.ratings_view()
        current = self.controller.current_name
        self.table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            if row.ok:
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
                item = QTableWidgetItem(text)
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, row.key)
                    if row.error:
                        item.setToolTip(row.error)
                if column in (2, 3, 4, 5):
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if row.name == current:
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
                    item.setBackground(QColor("#dcfce7"))
                elif row.ok:
                    item.setForeground(QColor("#15803d"))
                elif row.tested_at:
                    item.setForeground(QColor("#b91c1c"))
                self.table.setItem(index, column, item)

    def _selection_changed(self) -> None:
        self.apply_button.setEnabled(bool(self.table.selectedItems()))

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
