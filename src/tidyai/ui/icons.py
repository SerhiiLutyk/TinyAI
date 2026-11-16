"""Brand assets and icon helpers.

The icon is drawn from a small SVG so the executable, splash screen and About
page share one source of truth.  Rasterisation goes through QSvgRenderer, which
is available in the standard PySide6 wheels.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

ASSETS_DIR = Path(__file__).parent / "assets"
ICON_SVG = ASSETS_DIR / "tidyai.svg"


def brand_pixmap(size: int = 128, background: bool = False) -> QPixmap:
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    renderer = QSvgRenderer(str(ICON_SVG))
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    if background:
        painter.fillRect(pixmap.rect(), QColor("#0B1214"))
    renderer.render(painter, QRectF(0, 0, size, size))
    painter.end()
    return pixmap


def app_icon() -> QIcon:
    icon = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        icon.addPixmap(brand_pixmap(size))
    return icon


def splash_pixmap(width: int = 560, height: int = 300) -> QPixmap:
    """A wide branded splash card with the product name and tagline."""
    pixmap = QPixmap(width, height)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(QColor(11, 18, 20, 245))
    painter.setPen(QColor(255, 255, 255, 28))
    painter.drawRoundedRect(QRectF(0.5, 0.5, width - 1, height - 1), 20, 20)
    logo = brand_pixmap(132)
    painter.drawPixmap(40, 84, logo)
    font = painter.font()
    font.setPointSize(28)
    font.setBold(True)
    painter.setFont(font)
    painter.setPen(QColor("#F2F7F7"))
    painter.drawText(QRectF(196, 92, 340, 44), Qt.AlignmentFlag.AlignLeft, "TidyAI")
    font.setPointSize(11)
    font.setBold(False)
    painter.setFont(font)
    painter.setPen(QColor("#9FB4B8"))
    painter.drawText(
        QRectF(196, 140, 340, 60),
        Qt.AlignmentFlag.AlignLeft | Qt.TextFlag.TextWordWrap,
        "Safe, AI-assisted PC cleanup\nfor Windows",
    )
    painter.setPen(QColor("#2A3B3F"))
    painter.drawLine(196, 214, 500, 214)
    font.setPointSize(9)
    painter.setFont(font)
    painter.setPen(QColor("#6F8489"))
    painter.drawText(
        QRectF(196, 226, 340, 24),
        Qt.AlignmentFlag.AlignLeft,
        "Loading system information…",
    )
    painter.end()
    return pixmap
