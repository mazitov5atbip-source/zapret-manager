"""Иконка в системном трее и контекстное меню."""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QObject, QUrl
from PyQt6.QtGui import QAction, QActionGroup, QDesktopServices
from PyQt6.QtWidgets import QApplication, QMenu, QMessageBox, QSystemTrayIcon

from core import paths
from core.controller import STATUS_LABELS, Controller
from core.version import APP_NAME, APP_VERSION
from . import icons
from .window import MainWindow


class TrayApp(QObject):
    def __init__(self, controller: Controller, window: MainWindow) -> None:
        super().__init__()
        self.controller = controller
        self.window = window
        self._strategy_group: QActionGroup | None = None
        self._current_key: str | None = None

        self.tray = QSystemTrayIcon(icons.status_icon("stopped"), self)
        self.tray.setToolTip("Zapret Manager — остановлено")

        self.menu = QMenu()
        self.menu.setToolTipsVisible(True)
        self.status_action = self.menu.addAction("Состояние: Остановлено")
        self.status_action.setEnabled(False)
        self.strategy_action = self.menu.addAction("Стратегия: —")
        self.strategy_action.setEnabled(False)
        self.menu.addSeparator()

        self.reconnect_action = self.menu.addAction("Переподключить")
        self.best_action = self.menu.addAction("Найти лучшую стратегию")
        self.check_updates_action = self.menu.addAction("Проверить обновления zapret")
        self.update_action = self.menu.addAction("Обновить zapret…")
        self.update_action.setVisible(False)
        self.telegram_action = self.menu.addAction("Telegram: прокси…")
        self.bcu_action = self.menu.addAction("Удаление программ (BCU)")
        self.booster_action = self.menu.addAction("Дополнения (GearUP / Netch / BCU)")
        self.strategies_menu = self.menu.addMenu("Выбрать стратегию")
        self.menu.addSeparator()

        self.autostart_action = self.menu.addAction("Автозапуск вместе с Windows")
        self.autostart_action.setCheckable(True)
        self.autostart_action.setChecked(controller.config.settings.autostart)
        self.open_action = self.menu.addAction("Открыть окно логов и настроек")
        self.program_action = self.menu.addAction("Открыть папку программы")
        self.data_action = self.menu.addAction("Открыть папку данных")
        self.menu.addSeparator()
        self.quit_action = self.menu.addAction("Выход")

        self.tray.setContextMenu(self.menu)

        self.reconnect_action.triggered.connect(self.controller.reconnect)
        self.best_action.triggered.connect(self.window.start_full_benchmark)
        self.check_updates_action.triggered.connect(
            lambda: self.controller.check_updates(True)
        )
        self.update_action.triggered.connect(self.controller.install_update)
        self.telegram_action.triggered.connect(self._open_telegram_settings)
        self.bcu_action.triggered.connect(self.window.open_bcu)
        self.booster_action.triggered.connect(self.window.open_booster)
        self.open_action.triggered.connect(self.show_window)
        self.program_action.triggered.connect(
            lambda: self._open_folder(paths.app_dir())
        )
        self.data_action.triggered.connect(
            lambda: self._open_folder(paths.data_dir())
        )
        self.quit_action.triggered.connect(self.quit)
        self.autostart_action.toggled.connect(self._toggle_autostart)
        self.tray.activated.connect(self._on_activated)

        self.controller.status_changed.connect(self.update_status)
        self.controller.strategy_changed.connect(self.update_strategy)
        self.controller.strategies_changed.connect(lambda _items: self.rebuild_strategies())
        self.controller.ratings_changed.connect(lambda _rows: self.update_strategy(self.controller.current_name))
        self.controller.notify.connect(self.show_notification)
        self.controller.autostart_changed.connect(self.update_autostart)
        self.controller.update_available.connect(self.on_update_available)

        self.rebuild_strategies()
        self.tray.show()
        self.update_status(controller.status, controller.status_detail)
        self.update_strategy(controller.current_name)

    # ---------------------------------------------------------------- updates
    def update_status(self, status: str, detail: str) -> None:
        self.tray.setIcon(icons.status_icon(status))
        label = STATUS_LABELS.get(status, status)
        self.status_action.setText(f"Состояние: {label}")
        self.status_action.setToolTip(detail)
        name = self.controller.current_name or "—"
        tip = f"{APP_NAME} {APP_VERSION} — {label}\nСтратегия: {name}\n{detail}"
        self.tray.setToolTip(tip)
        busy = status in ("testing", "starting", "reconnecting")
        self.reconnect_action.setEnabled(not busy)
        self.best_action.setEnabled(not busy)
        self.strategies_menu.setEnabled(not busy)

    def on_update_available(self, info: object) -> None:
        if isinstance(info, dict) and info.get("tag"):
            self.update_action.setText(f"Обновить zapret до {info['tag']}")
            self.update_action.setVisible(True)
        else:
            self.update_action.setVisible(False)

    def update_strategy(self, name: str) -> None:
        self.strategy_action.setText(f"Стратегия: {name or '—'}")
        self.strategy_action.setToolTip(name)
        self._current_key = self.controller.current.key if self.controller.current else None
        if self._strategy_group is not None:
            for action in self._strategy_group.actions():
                action.setChecked(action.data() == self._current_key)

    def update_autostart(self, enabled: bool) -> None:
        self.autostart_action.blockSignals(True)
        self.autostart_action.setChecked(enabled)
        self.autostart_action.blockSignals(False)

    def rebuild_strategies(self) -> None:
        if self._strategy_group is not None:
            for action in list(self._strategy_group.actions()):
                self._strategy_group.removeAction(action)
            self._strategy_group.deleteLater()
            self._strategy_group = None
        self.strategies_menu.clear()
        group = QActionGroup(self)
        group.setExclusive(True)
        self._strategy_group = group
        self._current_key = self.controller.current.key if self.controller.current else None
        strategies = self.controller.strategies_ranked()
        if not strategies:
            placeholder = self.strategies_menu.addAction("Стратегии не найдены")
            placeholder.setEnabled(False)
            return

        for strategy in strategies:
            action = QAction(strategy.name, self)
            action.setCheckable(True)
            action.setData(strategy.key)
            action.setToolTip(strategy.filename)
            action.setChecked(strategy.key == self._current_key)
            action.triggered.connect(
                lambda _checked=False, key=strategy.key: self.controller.switch_to(key)
            )
            group.addAction(action)
            self.strategies_menu.addAction(action)

    def show_notification(self, level: str, title: str, message: str) -> None:
        icon = {
            "error": QSystemTrayIcon.MessageIcon.Critical,
            "warning": QSystemTrayIcon.MessageIcon.Warning,
        }.get(level, QSystemTrayIcon.MessageIcon.Information)
        if self.tray.isVisible():
            self.tray.showMessage(title, message, icon, 6000)

    # ----------------------------------------------------------------- window
    def show_window(self) -> None:
        self.window.showNormal()
        self.window.raise_()
        self.window.activateWindow()

    def _open_telegram_settings(self) -> None:
        self.show_window()
        self.window.focus_telegram()

    def _open_folder(self, folder: Path) -> None:
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            if self.window.isVisible() and not self.window.isMinimized():
                self.window.hide()
            else:
                self.show_window()

    # --------------------------------------------------------------- autostart
    def _toggle_autostart(self, checked: bool) -> None:
        ok, message = self.controller.set_autostart(checked)
        self.update_autostart(self.controller.config.settings.autostart)
        if not ok:
            QMessageBox.warning(None, "Автозапуск", f"Не удалось изменить автозапуск:\n{message}")

    # ------------------------------------------------------------------- quit
    def quit(self) -> None:
        self.menu.setEnabled(False)
        self.tray.hide()
        self.window.allow_close()
        self.window.close()
        self.controller.shutdown()
        QApplication.instance().quit()
