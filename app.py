"""Точка входа Zapret Manager.

Запуск из исходников:  python app.py
Диагностика:           python app.py --list-strategies
                       python app.py --selftest
"""

from __future__ import annotations

import ctypes
import sys
import traceback
from datetime import datetime
from pathlib import Path

_REPORT: list[str] = []


def _arg_value(args: list[str], name: str) -> str | None:
    if name in args:
        index = args.index(name)
        if index + 1 < len(args):
            return args[index + 1]
    for arg in args:
        if arg.startswith(name + "="):
            return arg.split("=", 1)[1]
    return None


def _emit(text: str = "") -> None:
    _REPORT.append(text)
    stream = sys.stdout
    if stream is None:
        return
    try:
        stream.write(text + "\n")
        stream.flush()
    except OSError:
        pass


def _diagnostics(root_arg: str | None, list_only: bool) -> int:
    from core import bcu, paths, probes
    from core.strategies import scan_strategies
    from core.version import APP_NAME, APP_VERSION

    # Читаемый русский текст в консоли Windows.
    try:
        ctypes.windll.kernel32.SetConsoleOutputCP(65001)
        if sys.stdout is not None:
            sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

    _emit(f"{APP_NAME} {APP_VERSION}")

    cfg_path = paths.config_path()
    explicit = root_arg
    configured = None
    if cfg_path.is_file():
        try:
            from core.config import Config

            configured = Config(cfg_path).zapret_root
        except Exception:  # noqa: BLE001
            configured = None

    root, candidates = paths.find_zapret_root(explicit, configured)
    _emit(f"config.json : {cfg_path}")
    _emit(f"admin       : {paths.is_admin()}")
    _emit(f"zapret root : {root if root else 'НЕ НАЙДЕНА'}")
    if candidates:
        _emit("кандидаты   : " + "; ".join(str(item) for item in candidates))

    if root is None:
        return 2

    strategies, warnings = scan_strategies(root)
    _emit(f"стратегий   : {len(strategies)}")
    if list_only:
        for strategy in strategies:
            _emit(f"  - {strategy.name} ({len(strategy.args)} арг.)")
            _emit(f"    {strategy.preview()[:300]}")
        if warnings:
            _emit("предупреждения:")
            for warning in warnings:
                _emit(f"  ! {warning}")
        return 0

    has_exe = (root / "bin" / "winws.exe").is_file() or (root / "bin" / "winws2.exe").is_file()
    _emit(f"winws.exe   : {'есть' if has_exe else 'НЕТ'}")
    executable = bcu.find_executable()
    _emit(f"BCU         : {'есть — ' + str(executable) if executable else 'нет'}")
    server = ""
    try:
        from core.config import Config

        server = Config(cfg_path).settings.minecraft_server.strip()
    except Exception:  # noqa: BLE001
        server = ""
    if server:
        ok, ms, error = probes.check_game_server(server, 5.0)
        state = f"доступен ({ms:.0f} мс)" if ok else f"НЕДОСТУПЕН — {error}"
        _emit(f"Сервер MC   : {server} — {state}")
    base = probes.base_internet_ok()
    _emit(f"интернет    : {'есть' if base else 'НЕТ'} (TCP 1.1.1.1/8.8.8.8)")
    if base:
        report = probes.check_targets(root, timeout=4.0, full=True)
        _emit(f"проверки    : {report.summary()}")
        for item in report.results:
            mark = "OK " if item.ok else "FAIL"
            _emit(f"  [{mark}] {item.name:<22} {item.ms if item.ms is not None else '-'} мс {item.error}")
    if warnings:
        _emit("предупреждения:")
        for warning in warnings:
            _emit(f"  ! {warning}")
    return 0 if strategies else 3


def main() -> int:
    args = list(sys.argv[1:])
    root_arg = _arg_value(args, "--root")
    list_only = "--list-strategies" in args
    selftest = "--selftest" in args
    autostart_mode = "--autostart" in args
    update_mode = "--update" in args
    no_elevate = "--no-elevate" in args
    report_arg = _arg_value(args, "--report")

    if "--version" in args:
        from core.version import APP_NAME, APP_VERSION

        print(f"{APP_NAME} {APP_VERSION}")
        return 0

    # Консольная диагностика не требует Qt и прав администратора.
    if list_only or selftest:
        _REPORT.clear()
        code = _diagnostics(root_arg, list_only)
        if report_arg:
            try:
                Path(report_arg).write_text("\n".join(_REPORT), encoding="utf-8")
            except OSError:
                pass
        return code

    from core import paths

    if not paths.is_admin() and not no_elevate:
        if paths.relaunch_as_admin(args):
            return 0
        paths.message_box(
            "Не удалось получить права администратора.\n\n"
            "WinDivert и winws.exe работают на уровне драйвера — без прав администратора "
            "обход DPI невозможен.",
            "Zapret Manager",
        )
        return 1

    instance = paths.SingleInstance()
    if not instance.acquire():
        paths.message_box(
            "Zapret Manager уже запущен.\nНайдите его иконку в системном трее.",
            "Zapret Manager",
        )
        return 1

    try:
        return _run_gui(root_arg, autostart_mode, update_mode)
    finally:
        instance.release()


def _run_gui(root_arg: str | None, autostart_mode: bool, update_mode: bool = False) -> int:
    from PyQt6.QtCore import QTimer
    from PyQt6.QtGui import QFont
    from PyQt6.QtWidgets import QApplication, QSystemTrayIcon

    from core import paths
    from core.config import Config
    from core.controller import Controller
    from core.version import APP_ID, APP_NAME, APP_VERSION
    from ui import icons
    from ui.tray import TrayApp
    from ui.window import MainWindow

    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except Exception:  # noqa: BLE001
        pass

    config_file = paths.config_path()
    first_run = not config_file.is_file()
    config = Config(config_file)
    root, candidates = paths.find_zapret_root(root_arg, config.zapret_root)
    if root is not None and str(root) != config.zapret_root:
        config.zapret_root = str(root)

    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(APP_VERSION)
    app.setOrganizationName("Flowseal")
    app.setQuitOnLastWindowClosed(False)
    app.setStyle("Fusion")
    app.setWindowIcon(icons.app_icon())
    font = QFont("Segoe UI", 10)
    app.setFont(font)
    app.setStyleSheet(STYLESHEET)

    controller = Controller(config, root)
    window = MainWindow(controller, icons.app_icon())

    tray_available = QSystemTrayIcon.isSystemTrayAvailable()
    tray: TrayApp | None = None
    if tray_available:
        tray = TrayApp(controller, window)
    else:
        # Без трея окно должно уметь закрываться по-настоящему.
        window.allow_close()
        app.setQuitOnLastWindowClosed(True)
        controller.log_message("WARN", "Системный трей недоступен — работа только через окно")

    controller.start()
    app.aboutToQuit.connect(controller.shutdown)

    if update_mode:
        # Тихий режим обновления: проверить zapret, затем обновить менеджер.
        window.hide()
        if tray is not None:
            tray.tray.hide()
        QTimer.singleShot(2500, controller.update_all)
        QTimer.singleShot(180_000, app.quit)
        return app.exec()

    if root is None:
        window.show()
        QTimer.singleShot(300, window.prompt_for_root)
    else:
        hide_to_tray = tray is not None and (
            autostart_mode or (config.settings.start_minimized and not first_run)
        )
        if hide_to_tray:
            assert tray is not None
            window.hide()
            tray.show_notification("info", "Zapret Manager", "Приложение работает в трее")
        else:
            window.show()

    return app.exec()


STYLESHEET = """
QWidget {
    color: #0f172a;
}
QMainWindow, QDialog {
    background: #f1f5f9;
}
QLabel#appTitle {
    font-size: 14pt;
    font-weight: 700;
    color: #0f172a;
}
QFrame#sidebar {
    background: #f8fafc;
    border: 1px solid #e2e8f0;
    border-radius: 14px;
}
QToolButton#sitesButton {
    background: #ffffff;
    color: #334155;
    border: 1px solid #cbd5e1;
    border-radius: 8px;
    padding: 6px 12px;
    font-weight: 600;
}
QToolButton#sitesButton:hover {
    background: #f1f5f9;
}
QToolButton#sitesButton::menu-indicator {
    subcontrol-origin: padding;
    subcontrol-position: center right;
    right: 6px;
}
QFrame#statusCard {
    background: #ffffff;
    border: 1px solid #e2e8f0;
    border-radius: 14px;
}
QLabel#statusTitle {
    font-size: 16pt;
    font-weight: 600;
    color: #334155;
}
QLabel#statusDetail { color: #475569; }
QLabel#caption {
    color: #64748b;
    font-size: 8pt;
    font-weight: 600;
    letter-spacing: 1px;
}
QLabel#strategyName {
    font-size: 11pt;
    font-weight: 600;
    color: #1d4ed8;
}
QLabel#optionTitle {
    font-size: 10pt;
    font-weight: 600;
    color: #334155;
}
QLabel#optionState {
    font-size: 9pt;
    font-weight: 700;
    color: #64748b;
}
QLabel#servicePill {
    font-size: 8pt;
    font-weight: 600;
}
QLabel#footer {
    color: #64748b;
    font-size: 9pt;
}
QPushButton {
    background: #ffffff;
    border: 1px solid #cbd5e1;
    border-radius: 8px;
    padding: 7px 14px;
}
QPushButton:hover { background: #f8fafc; border-color: #94a3b8; }
QPushButton:pressed { background: #e2e8f0; }
QPushButton:disabled { color: #94a3b8; background: #f1f5f9; }
QPushButton#primary {
    background: #2563eb;
    border-color: #2563eb;
    color: #ffffff;
    font-weight: 600;
}
QPushButton#primary:hover { background: #1d4ed8; }
QPushButton#primary:disabled { background: #93c5fd; border-color: #93c5fd; color: #eff6ff; }
QTabWidget::pane {
    border: 1px solid #e2e8f0;
    border-radius: 10px;
    background: #ffffff;
    top: -1px;
}
QTabBar::tab {
    background: transparent;
    padding: 8px 18px;
    color: #64748b;
    border: none;
}
QTabBar::tab:selected { color: #1d4ed8; font-weight: 600; }
QTabBar::tab:hover { color: #1d4ed8; }
QTableWidget {
    border: none;
    background: #ffffff;
    alternate-background-color: #f8fafc;
    selection-background-color: #dbeafe;
    selection-color: #0f172a;
}
QTableWidget::item { padding: 5px; }
QHeaderView::section {
    background: #f8fafc;
    border: none;
    border-bottom: 1px solid #e2e8f0;
    padding: 7px;
    color: #475569;
    font-weight: 600;
}
QPlainTextEdit#logView {
    background: #0f172a;
    color: #e2e8f0;
    border: none;
    border-radius: 8px;
    padding: 6px;
}
QGroupBox {
    background: #ffffff;
    border: 1px solid #e2e8f0;
    border-radius: 10px;
    margin-top: 12px;
    padding: 14px 12px 10px 12px;
    font-weight: 600;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 4px;
    color: #334155;
}
QLineEdit {
    background: #ffffff;
    border: 1px solid #cbd5e1;
    border-radius: 6px;
    padding: 5px 8px;
}
QCheckBox { spacing: 8px; font-weight: 400; }
QProgressBar {
    background: #e2e8f0;
    border: none;
    border-radius: 3px;
    text-align: center;
    color: #64748b;
    font-size: 8pt;
}
QProgressBar::chunk { background: #f59e0b; border-radius: 3px; }
QMenu {
    background: #ffffff;
    border: 1px solid #e2e8f0;
    padding: 6px;
}
QMenu::item { padding: 6px 26px 6px 12px; border-radius: 6px; }
QMenu::item:selected { background: #eff6ff; color: #1d4ed8; }
QMenu::separator { height: 1px; background: #e2e8f0; margin: 4px 8px; }
QToolTip {
    background: #0f172a;
    color: #e2e8f0;
    border: none;
    padding: 5px 8px;
}
"""


def _crash(exc: BaseException) -> int:
    """Показывает понятное окно вместо traceback PyInstaller и пишет crash-лог."""
    details = traceback.format_exc()
    log_path: Path | None = None
    try:
        from core import paths as app_paths

        log_path = app_paths.logs_dir() / f"crash-{datetime.now():%Y%m%d-%H%M%S}.log"
        log_path.write_text(details, encoding="utf-8")
    except Exception:  # noqa: BLE001
        log_path = None
    try:
        from PyQt6.QtWidgets import QApplication, QMessageBox

        app = QApplication.instance() or QApplication(sys.argv)
        message = f"Непредвиденная ошибка:\n{exc}"
        if log_path is not None:
            message += f"\n\nПодробности сохранены в:\n{log_path}"
        QMessageBox.critical(None, "Zapret Manager", message)
        app.quit()
    except Exception:  # noqa: BLE001
        pass
    return 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001
        raise SystemExit(_crash(exc))
