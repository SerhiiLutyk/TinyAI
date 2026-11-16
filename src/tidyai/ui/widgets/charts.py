"""Custom-painted widgets: health ring, sparkline and usage bars.

Everything here is deliberately lightweight (QPainter, no QtCharts) so the
dashboard can update once per second without affecting UI responsiveness.
"""

from __future__ import annotations

from collections import deque
from typing import Final

from PySide6.QtCore import Property, QEasingCurve, QPointF, QPropertyAnimation, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

from tidyai.ui.theme import RISK_COLORS, accent_text, is_dark, subtle_text

BAND_COLORS: Final[dict[str, str]] = {
    "excellent": "#2E9E5B",
    "good": "#36A57A",
    "fair": "#C98A1B",
    "poor": "#C05252",
}


class HealthRing(QWidget):
    """Animated circular score indicator with an accessible text label."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._value = 0.0
        self._target = 0
        self._band = "fair"
        self.setFixedSize(168, 168)
        self._animation = QPropertyAnimation(self, b"value", self)
        self._animation.setDuration(900)
        self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)

    def _get_value(self) -> float:
        return self._value

    def _set_value(self, value: float) -> None:
        self._value = value
        self.update()

    value = Property(float, _get_value, _set_value)

    def set_score(self, score: int, band: str, *, animated: bool = True) -> None:
        self._target = max(0, min(100, score))
        self._band = band
        if not animated:
            self._value = float(self._target)
            self.update()
            return
        self._animation.stop()
        self._animation.setStartValue(self._value)
        self._animation.setEndValue(float(self._target))
        self._animation.start()

    def paintEvent(self, event: object) -> None:  # noqa: ARG002 - Qt API
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(14, 14, self.width() - 28, self.height() - 28)
        pen_width = 12
        track_color = QColor(255, 255, 255, 22) if is_dark() else QColor(0, 0, 0, 20)
        painter.setPen(QPen(track_color, pen_width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawArc(rect, 0, 360 * 16)

        color = QColor(BAND_COLORS.get(self._band, accent_text()))
        gradient = QLinearGradient(rect.topLeft(), rect.bottomRight())
        gradient.setColorAt(0.0, color.lighter(125))
        gradient.setColorAt(1.0, color)
        painter.setPen(QPen(gradient, pen_width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        span = int(-360 * 16 * (self._value / 100.0))
        painter.drawArc(rect, 90 * 16, span)

        painter.setPen(QColor("#FFFFFF") if is_dark() else QColor("#101820"))
        font = QFont(self.font())
        font.setPointSize(30)
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, str(round(self._value)))

        font.setPointSize(9)
        font.setBold(False)
        painter.setFont(font)
        painter.setPen(QColor(subtle_text()))
        painter.drawText(
            QRectF(rect.left(), rect.center().y() + 26, rect.width(), 20),
            Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
            "/ 100",
        )
        painter.end()


class MiniBar(QWidget):
    """A small rounded progress bar with a semantic colour."""

    def __init__(self, *, height: int = 6, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._fraction = 0.0
        self._color = accent_text()
        self.setFixedHeight(height)
        self.setSizePolicy(self.sizePolicy().horizontalPolicy(), self.sizePolicy().verticalPolicy())

    def set_fraction(self, fraction: float, color: str | None = None) -> None:
        self._fraction = max(0.0, min(1.0, fraction))
        if color:
            self._color = color
        self.update()

    def paintEvent(self, event: object) -> None:  # noqa: ARG002
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        radius = self.height() / 2
        track = QColor(255, 255, 255, 24) if is_dark() else QColor(0, 0, 0, 18)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(track)
        painter.drawRoundedRect(QRectF(0, 0, self.width(), self.height()), radius, radius)
        width = self.width() * self._fraction
        if width > 0:
            painter.setBrush(QColor(self._color))
            bar_rect = QRectF(0, 0, max(width, radius * 2), self.height())
            painter.drawRoundedRect(bar_rect, radius, radius)
        painter.end()


class SparklineChart(QWidget):
    """Three-series live chart (CPU, RAM, disk I/O) drawn with cubic smoothing."""

    COLORS: Final[dict[str, str]] = {
        "cpu": "#12B5A6",
        "ram": "#8B7CF6",
        "disk": "#E0A43A",
    }

    def __init__(self, *, capacity: int = 60, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._cpu: deque[float] = deque(maxlen=capacity)
        self._ram: deque[float] = deque(maxlen=capacity)
        self._disk: deque[float] = deque(maxlen=capacity)
        self._capacity = capacity
        self.setMinimumHeight(130)
        self.setSizePolicy(self.sizePolicy().horizontalPolicy(), self.sizePolicy().verticalPolicy())

    def append(self, cpu: float, ram: float, disk_mbps: float) -> None:
        self._cpu.append(max(0.0, min(100.0, cpu)))
        self._ram.append(max(0.0, min(100.0, ram)))
        self._disk.append(max(0.0, min(100.0, disk_mbps)))
        self.update()

    def seed(self, cpu: list[float], ram: list[float], disk: list[float]) -> None:
        self._cpu.clear()
        self._ram.clear()
        self._disk.clear()
        for value in cpu[-self._capacity :]:
            self._cpu.append(value)
        for value in ram[-self._capacity :]:
            self._ram.append(value)
        for value in disk[-self._capacity :]:
            self._disk.append(value)
        self.update()

    def samples(self) -> tuple[list[float], list[float], list[float]]:
        return list(self._cpu), list(self._ram), list(self._disk)

    def paintEvent(self, event: object) -> None:  # noqa: ARG002
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        width = self.width()
        height = self.height()
        grid_color = QColor(255, 255, 255, 16) if is_dark() else QColor(0, 0, 0, 12)
        pen = QPen(grid_color, 1)
        painter.setPen(pen)
        for index in range(1, 4):
            y = height * index / 4
            painter.drawLine(QPointF(0, y), QPointF(width, y))
        for index in range(1, 6):
            x = width * index / 6
            painter.drawLine(QPointF(x, 0), QPointF(x, height))

        def draw_series(values: list[float], color: str, *, fill: bool) -> None:
            if not values:
                return
            path = QPainterPath()
            step = width / max(1, self._capacity - 1)
            start_x = width - step * (len(values) - 1)
            points = [
                QPointF(start_x + index * step, height - (value / 100.0) * (height - 8) - 4)
                for index, value in enumerate(values)
            ]
            path.moveTo(points[0])
            for index in range(1, len(points)):
                previous = points[index - 1]
                current = points[index]
                control = (previous.x() + current.x()) / 2
                path.cubicTo(control, previous.y(), control, current.y(), current.x(), current.y())
            if fill and len(points) > 1:
                area = QPainterPath(path)
                area.lineTo(points[-1].x(), height)
                area.lineTo(points[0].x(), height)
                area.closeSubpath()
                gradient = QLinearGradient(0, 0, 0, height)
                base = QColor(color)
                base.setAlpha(70)
                gradient.setColorAt(0.0, base)
                base.setAlpha(0)
                gradient.setColorAt(1.0, base)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(gradient)
                painter.drawPath(area)
            painter.setPen(QPen(QColor(color), 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(path)

        draw_series(list(self._disk), self.COLORS["disk"], fill=False)
        draw_series(list(self._ram), self.COLORS["ram"], fill=False)
        draw_series(list(self._cpu), self.COLORS["cpu"], fill=True)
        painter.end()


class Donut(QWidget):
    """Small disk-usage donut used in the dashboard storage card."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._fraction = 0.0
        self._label = ""
        self.setFixedSize(82, 82)

    def set_usage(self, used_fraction: float, label: str) -> None:
        self._fraction = max(0.0, min(1.0, used_fraction))
        self._label = label
        self.update()

    def paintEvent(self, event: object) -> None:  # noqa: ARG002
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(7, 7, self.width() - 14, self.height() - 14)
        painter.setPen(
            QPen(
                QColor(255, 255, 255, 26) if is_dark() else QColor(0, 0, 0, 20),
                8,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
            )
        )
        painter.drawArc(rect, 0, 360 * 16)
        color = QColor(RISK_COLORS["safe"])
        if self._fraction > 0.9:
            color = QColor(RISK_COLORS["keep"])
        elif self._fraction > 0.75:
            color = QColor(RISK_COLORS["review"])
        painter.setPen(QPen(color, 8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawArc(rect, 90 * 16, int(-360 * 16 * self._fraction))
        painter.setPen(QColor("#FFFFFF") if is_dark() else QColor("#101820"))
        font = QFont(self.font())
        font.setPointSize(11)
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self._label)
        painter.end()
