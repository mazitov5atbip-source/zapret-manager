"""Главное окно: статус, таблица стратегий, логи и настройки."""

from __future__ import annotations

import html
from pathlib import Path

from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtGui import QColor, QDesktopServices, QFont, QIcon
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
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
    QVBoxLayout,
    QWidget,
)

from core import bcu, paths, telegram, updater
from core.controller import (
    STATUS_ACTIVE,
    STATUS_ERROR,
    STATUS_LABELS,
    STATUS_NO_INTERNET,
    Controller,
)
from core.version import APP_NAME, APP_VERSION
from . import brand_icons, icons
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
        self._log_lines: list[tuple[str, str]] = []
        self._zapret_update: str | None = None
        self._manager_update: str | None = None

        self.setWindowTitle(f"{APP_NAME} {APP_VERSION} — обход DPI")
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

    # -------------------------------------------------------------------- ui
    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root_layout = QVBoxLayout(central)
        root_layout.setContentsMargins(16, 14, 16, 10)
        root_layout.setSpacing(10)

        header = QHBoxLayout()
        header.setSpacing(8)
        title = QLabel(f"{APP_NAME} {APP_VERSION}")
        title.setObjectName("appTitle")
        subtitle = QLabel("обход DPI")
        subtitle.setObjectName("footer")
        header.addWidget(title)
        header.addWidget(subtitle)
        header.addStretch(1)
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
        self.addon_more = QPushButton("+ Скоро: новые дополнения")
        self.addon_more.setEnabled(False)
        self.addon_more.setToolTip("Здесь будут появляться новые программы")
        programs_layout.addWidget(self.addon_more)
        side.addWidget(programs_box)
        side.addStretch(1)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(8)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_strategies_tab(), "Стратегии")
        self.tabs.addTab(self._build_logs_tab(), "Логи")
        self.tabs.addTab(self._build_settings_tab(), "Настройки")
        self.tabs.tabBar().hide()
        self.tabs.currentChanged.connect(lambda _index: self._update_menu_state())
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
        self._refresh_bcu()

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
        for button in (
            self.bench_button,
            self.stop_button,
            self.cancel_button,
            self.rescan_button,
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
        self.minecraft_edit = QLineEdit()
        self.minecraft_edit.setPlaceholderText(
            "host:port, например gtnh-tst.jdi.su:25565"
        )
        self.minecraft_edit.setToolTip(
            "Необязательно. TCP-проверка игрового сервера при старте и в watchdog; "
            "хост добавляется в исключения zapret."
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
        form.addRow("Игровой сервер", self.minecraft_edit)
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
        self.rutracker_switch.toggled.connect(self._update_rutracker_state)
        self.rutracker_switch.toggled.connect(self._apply_settings)
        self.auto_update_check.toggled.connect(self._apply_settings)
        self.autostart_check.toggled.connect(self._on_autostart_toggled)
        self.minecraft_edit.editingFinished.connect(self._apply_settings)
        self.bcu_button.clicked.connect(self._bcu_action)

        self.controller.update_available.connect(self._on_update_available)
        self.controller.bcu_changed.connect(self._on_bcu_changed)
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
            self.minecraft_edit,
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
            self.minecraft_edit.setText(settings.minecraft_server)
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

    def _update_rutracker_state(self, checked: bool) -> None:
        self.rutracker_state.setText("ON" if checked else "OFF")
        color = "#15803d" if checked else "#64748b"
        self.rutracker_state.setStyleSheet(f"color: {color};")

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
            minecraft_server=self.minecraft_edit.text().strip(),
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
        chosen = menu.exec(
            self.menu_button.mapToGlobal(self.menu_button.rect().bottomRight())
        )
        if chosen == strategies:
            self.tabs.setCurrentIndex(0)
        elif chosen == settings:
            self.tabs.setCurrentIndex(2)
        elif chosen == logs:
            self.tabs.setCurrentIndex(1)

    def _update_menu_state(self) -> None:
        names = {0: "Стратегии", 1: "Логи", 2: "Настройки"}
        current = names.get(self.tabs.currentIndex())
        if current:
            self.menu_button.setToolTip(f"Меню (открыто: {current})")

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
        else:
            self.bcu_status_label.setText(
                "Не установлен. Портативная версия ~80 МБ, без .NET и установки."
            )
            self.bcu_button.setText("Скачать BCU")
        self.bcu_button.setEnabled(True)

    def _on_bcu_changed(self, _installed: bool) -> None:
        self._refresh_bcu()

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
        backups = updater.list_backups(paths.data_dir() / "backup")
        if not backups:
            QMessageBox.information(
                self, "Откат zapret", "Резервных копий пока нет."
            )
            return
        answer = QMessageBox.question(
            self,
            "Откат zapret",
            f"Восстановить резервную копию «{backups[0].name}»?\n"
            "Текущие файлы zapret будут заменены.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.controller.restore_backup()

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
        for key, label in self.service_labels.items():
            state = data.get(key)
            if state is None:
                border, background, text = "#cbd5e1", "#f8fafc", "нет данных"
            elif state:
                border, background, text = "#22c55e", "#f0fdf4", "доступен"
            else:
                border, background, text = "#94a3b8", "#f1f5f9", "недоступен"
            label.setStyleSheet(
                f"background:{background}; "
                f"border:3px solid {border}; border-radius:23px;"
            )
            label.setPixmap(brand_icons.service_pixmap(key, 26, state))
            title = self._service_titles.get(key, key)
            label.setToolTip(f"{title}: {text}")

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
        query = self.log_search.text().strip().casefold() if hasattr(self, "log_search") else ""
        return not query or query in line.casefold()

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
        error_action = menu.addAction("Показать ошибку")
        error_action.setEnabled(bool(error))
        copy_action = menu.addAction("Скопировать имя")
        chosen = menu.exec(self.table.viewport().mapToGlobal(position))
        if chosen == apply_action:
            self._apply_selected()
        elif chosen == error_action:
            QMessageBox.information(self, "Ошибка стратегии", error or "Ошибок нет")
        elif chosen == copy_action:
            QApplication.clipboard().setText(name_item.text())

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
