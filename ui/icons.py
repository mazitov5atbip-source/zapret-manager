"""Иконки трея/окна, рисуются кодом (без внешних png)."""

from __future__ import annotations

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QIcon,
    QPainter,
    QPen,
    QPixmap,
    QRadialGradient,
)

COLORS = {
    "active": "#22c55e",
    "testing": "#f59e0b",
    "reconnecting": "#f59e0b",
    "starting": "#f59e0b",
    "no_internet": "#ef4444",
    "error": "#ef4444",
    "stopped": "#94a3b8",
}

GLYPHS = {
    "active": "check",
    "testing": "dots",
    "reconnecting": "dots",
    "starting": "dots",
    "no_internet": "alert",
    "error": "alert",
    "stopped": "minus",
}

SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)


def _draw(size: int, color: str, glyph: str) -> QPixmap:
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

    margin = size * 0.045
    rect = QRectF(margin, margin, size - margin * 2, size - margin * 2)

    base = QColor(color)
    gradient = QRadialGradient(
        QPointF(rect.left() + rect.width() * 0.32, rect.top() + rect.height() * 0.28),
        rect.width() * 0.95,
    )
    gradient.setColorAt(0.0, base.lighter(135))
    gradient.setColorAt(1.0, base.darker(118))
    painter.setPen(QPen(base.darker(145), max(1.0, size * 0.03)))
    painter.setBrush(QBrush(gradient))
    painter.drawEllipse(rect)

    # Блик сверху
    highlight = QRadialGradient(
        QPointF(rect.center().x(), rect.top() + rect.height() * 0.22),
        rect.width() * 0.5,
    )
    highlight.setColorAt(0.0, QColor(255, 255, 255, 70))
    highlight.setColorAt(1.0, QColor(255, 255, 255, 0))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(highlight))
    painter.drawEllipse(
        QRectF(
            rect.left() + rect.width() * 0.14,
            rect.top() + rect.height() * 0.06,
            rect.width() * 0.72,
            rect.height() * 0.55,
        )
    )

    pen = QPen(QColor("#ffffff"), max(1.4, size * 0.095))
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    cx, cy = rect.center().x(), rect.center().y()
    if glyph == "check":
        painter.drawPolyline(
            [
                QPointF(cx - size * 0.20, cy + size * 0.01),
                QPointF(cx - size * 0.05, cy + size * 0.16),
                QPointF(cx + size * 0.21, cy - size * 0.16),
            ]
        )
    elif glyph == "alert":
        painter.drawLine(
            QPointF(cx, cy - size * 0.20), QPointF(cx, cy + size * 0.06)
        )
        painter.setBrush(QColor("#ffffff"))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(QPointF(cx, cy + size * 0.20), size * 0.055, size * 0.055)
    elif glyph == "dots":
        painter.setBrush(QColor("#ffffff"))
        painter.setPen(Qt.PenStyle.NoPen)
        radius = size * 0.052
        for offset in (-0.17, 0.0, 0.17):
            painter.drawEllipse(QPointF(cx + size * offset, cy), radius, radius)
    elif glyph == "minus":
        painter.drawLine(
            QPointF(cx - size * 0.19, cy), QPointF(cx + size * 0.19, cy)
        )
    painter.end()
    return pixmap


def status_icon(status: str) -> QIcon:
    color = COLORS.get(status, COLORS["stopped"])
    glyph = GLYPHS.get(status, "minus")
    icon = QIcon()
    for size in SIZES:
        icon.addPixmap(_draw(size, color, glyph))
    return icon


def app_icon() -> QIcon:
    return status_icon("active")
