"""Окно деталей стратегии."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PyQt6.QtCore import QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)


class StrategyDetailsDialog(QDialog):
    def __init__(
        self,
        parent,
        strategy: Any,
        rating: dict[str, Any] | None,
        log_path: Path | None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Детали: {strategy.name}")
        self.resize(760, 480)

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
        rating = rating or {}
        if rating:
            lines.append(
                f"Последняя проверка: {rating.get('tested_at', '—')}, "
                f"успех {rating.get('success_rate', '—')}"
            )
            if rating.get("error"):
                lines.append("Ошибка: " + str(rating["error"]))
        lines += ["", "Аргументы:", " ".join(strategy.args)]
        if log_path:
            lines += ["", "Лог winws: " + str(log_path)]

        layout = QVBoxLayout(self)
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
        close_button.clicked.connect(self.accept)
