"""Темы оформления приложения."""

from __future__ import annotations

from PyQt6.QtWidgets import QApplication

DARK_QSS = """
QWidget { color: #e2e8f0; }
QMainWindow, QDialog { background: #0f172a; }
QFrame#sidebar { background: #111827; border-color: #1f2937; }
QFrame#statusCard { background: #111827; border-color: #1f2937; }
QGroupBox {
    background: #111827;
    border-color: #1f2937;
    color: #cbd5e1;
}
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QPlainTextEdit, QTextEdit {
    background: #0b1220;
    color: #e2e8f0;
    border: 1px solid #334155;
    border-radius: 6px;
    padding: 4px 6px;
}
QTableWidget {
    background: #0b1220;
    alternate-background-color: #111827;
    color: #e2e8f0;
    gridline-color: #1f2937;
}
QHeaderView::section {
    background: #111827;
    color: #cbd5e1;
    border: 1px solid #1f2937;
    padding: 6px;
}
QPushButton {
    background: #1e293b;
    color: #e2e8f0;
    border: 1px solid #334155;
    border-radius: 6px;
    padding: 5px 10px;
}
QPushButton:hover { background: #334155; }
QMenu {
    background: #111827;
    color: #e2e8f0;
    border: 1px solid #334155;
}
QMenu::item:selected { background: #1d4ed8; }
QToolTip { background: #020617; color: #e2e8f0; }
QLabel#statusTitle { color: #e2e8f0; }
QLabel#statusDetail { color: #94a3b8; }
QLabel#strategyName { color: #93c5fd; }
QLabel#footer { color: #94a3b8; }
QLabel#appTitle { color: #e2e8f0; }
QLabel#caption { color: #94a3b8; }
QLabel#optionTitle { color: #cbd5e1; }
QLabel#optionState { color: #94a3b8; }
QGroupBox::title { color: #cbd5e1; }
"""


def apply_theme(app: QApplication, base_stylesheet: str, theme: str) -> None:
    value = str(theme or "light")
    app.setStyleSheet(base_stylesheet + (DARK_QSS if value == "dark" else ""))
