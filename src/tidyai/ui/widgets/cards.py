"""Reusable building blocks: translated labels, cards, badges and tiles."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, cast

from PySide6.QtCore import QEasingCurve, QEvent, QObject, QRectF, Qt, QVariantAnimation
from PySide6.QtGui import (
    QColor,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QFrame,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import FluentIcon, Theme, setCustomStyleSheet

from tidyai.core.i18n import tr
from tidyai.ui.theme import RADIUS_L, RISK_ICONS, SPACE_M, SPACE_S, color, is_dark
from tidyai.ui.widgets.charts import MiniBar

DANGER_LIGHT = "#C81E1E"
DANGER_DARK = "#F87171"


class Label(QLabel):
    """A themed label that can re-translate itself.

    ``role`` picks the typography from the application stylesheet.  Pass ``key``
    for translatable text; dynamic text is set with :meth:`setText`.
    """

    def __init__(
        self,
        key: str = "",
        role: str = "body",
        *,
        text: str = "",
        wrap: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setProperty("role", role)
        self.setWordWrap(wrap)
        self.setTextFormat(Qt.TextFormat.PlainText)
        if key:
            self.setProperty("i18n", key)
            self.setText(tr(key))
        else:
            self.setText(text)


def translated(button: Any, key: str) -> Any:
    """Give a button a translation key so pages can re-translate it."""
    button.setProperty("i18n", key)
    button.setText(tr(key))
    return button


def mark_dangerous(button: Any) -> Any:
    """Red outline for actions that cannot be undone; never the highlighted one."""
    qss = (
        "PushButton {{ color: {color}; border: 1px solid {edge}; }}"
        "PushButton:disabled {{ color: rgba(128, 128, 128, 0.7); }}"
    )
    setCustomStyleSheet(
        button,
        qss.format(color=DANGER_LIGHT, edge="rgba(200, 30, 30, 0.45)"),
        qss.format(color=DANGER_DARK, edge="rgba(248, 113, 113, 0.5)"),
    )
    button.setIcon(FluentIcon.CLOSE.colored(QColor(DANGER_LIGHT), QColor(DANGER_DARK)))
    return button


def retranslate_tree(root: QWidget) -> None:
    for widget in [*root.findChildren(QLabel), *root.findChildren(QAbstractButton)]:
        key = widget.property("i18n")
        if key:
            widget.setText(tr(str(key)))


def clear_layout(layout: Any) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.hide()
            widget.deleteLater()
        elif item.layout() is not None:
            clear_layout(item.layout())


class _Click(QObject):
    def __init__(self, parent: QWidget, callback: Callable[[], None]) -> None:
        super().__init__(parent)
        self._callback = callback

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if (
            event.type() == QEvent.Type.MouseButtonRelease
            and cast(QMouseEvent, event).button() == Qt.MouseButton.LeftButton
            and cast(QWidget, watched)
            .rect()
            .contains(cast(QMouseEvent, event).position().toPoint())
        ):
            self._callback()
            return True
        return False


def make_clickable(widget: QWidget, callback: Callable[[], None], tooltip_key: str = "") -> None:
    """Let a plain widget act as a link: hand cursor and left click."""
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    if tooltip_key:
        widget.setToolTip(tr(tooltip_key))
    widget.installEventFilter(_Click(widget, callback))


class Card(QFrame):
    """Rounded surface with an optional hover highlight."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        padding: int = SPACE_M,
        hoverable: bool = False,
        name: str = "card",
    ) -> None:
        super().__init__(parent)
        self.setObjectName(name)
        self.setProperty("hoverable", hoverable)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(padding, padding, padding, padding)
        self._layout.setSpacing(SPACE_S)

    @property
    def content(self) -> QVBoxLayout:
        return self._layout

    def set_selected(self, selected: bool) -> None:
        self.setProperty("selected", selected)
        self.style().unpolish(self)
        self.style().polish(self)


class HeroCard(Card):
    """A card with a soft accent gradient, used once per page."""

    def paintEvent(self, event: object) -> None:  # noqa: ARG002 - Qt API
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        shape = QPainterPath()
        shape.addRoundedRect(rect, RADIUS_L, RADIUS_L)
        painter.fillPath(shape, QColor(color("surface")))
        gradient = QLinearGradient(rect.topLeft(), rect.bottomRight())
        first, second = QColor(color("accent")), QColor(color("accent2"))
        first.setAlpha(58 if is_dark() else 44)
        second.setAlpha(30 if is_dark() else 26)
        clear = QColor(first)
        clear.setAlpha(0)
        gradient.setColorAt(0.0, first)
        gradient.setColorAt(0.5, clear)
        gradient.setColorAt(1.0, second)
        painter.fillPath(shape, gradient)
        edge = QColor(color("accent"))
        edge.setAlpha(80)
        painter.setPen(QPen(edge, 1))
        painter.drawPath(shape)
        painter.end()


class IconBadge(QWidget):
    """A Fluent icon on a tinted rounded square."""

    def __init__(self, icon: FluentIcon, parent: QWidget | None = None, *, size: int = 40) -> None:
        super().__init__(parent)
        self.icon = icon
        self.setFixedSize(size, size)

    def paintEvent(self, event: object) -> None:  # noqa: ARG002
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect())
        gradient = QLinearGradient(rect.topLeft(), rect.bottomRight())
        first, second = QColor(color("accent")), QColor(color("accent2"))
        gradient.setColorAt(0.0, first)
        gradient.setColorAt(1.0, second)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(gradient)
        painter.drawRoundedRect(rect, rect.width() * 0.3, rect.width() * 0.3)
        inset = rect.width() * 0.27
        # Theme.DARK renders the white variant, readable on the accent fill.
        self.icon.render(painter, rect.adjusted(inset, inset, -inset, -inset), Theme.DARK)
        painter.end()


class RiskBadge(QLabel):
    """Pill for Safe / Review / Keep: icon, text and colour (never colour only)."""

    def __init__(self, risk: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.set_risk(risk)

    def set_risk(self, risk: str) -> None:
        value = getattr(risk, "value", str(risk))
        self.setProperty("risk", value)
        self.setText(f"{RISK_ICONS.get(value, '•')} {tr(f'risk.{value}')}")
        self.setToolTip(tr(f"risk.{value}_desc"))
        self.style().unpolish(self)
        self.style().polish(self)


class Pill(QLabel):
    """Small tag; ``tone`` is a risk name, ``neutral`` or ``accent``."""

    def __init__(self, text: str, tone: str = "neutral", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setProperty("risk", tone)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Maximum)


class InfoCard(Card):
    """Icon, caption, prominent value, detail and an optional usage bar."""

    def __init__(
        self,
        title_key: str,
        icon: FluentIcon,
        *,
        parent: QWidget | None = None,
        min_height: int = 132,
    ) -> None:
        super().__init__(parent, padding=18, hoverable=True)
        self.setMinimumHeight(min_height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        header = QHBoxLayout()
        header.setSpacing(14)
        self.badge = IconBadge(icon)
        header.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignTop)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        self.caption = Label(title_key, "caption")
        self.title_value = Label(role="strong", text="—", wrap=True)
        titles.addWidget(self.caption)
        titles.addWidget(self.title_value)
        header.addLayout(titles, 1)
        self.content.addLayout(header)
        self.content.addStretch(1)
        self.detail = Label(role="caption", wrap=True)
        self.content.addWidget(self.detail)
        self.bar = MiniBar()
        self.bar.setVisible(False)
        self.content.addWidget(self.bar)

    def set_value(self, value: str, detail: str = "") -> None:
        self.title_value.setText(value)
        self.detail.setText(detail)
        self.detail.setVisible(bool(detail))

    def set_bar(self, fraction: float, fill: str | None = None) -> None:
        self.bar.setVisible(True)
        self.bar.set_fraction(fraction, fill)


class StatTile(Card):
    """Compact KPI: icon, value and caption."""

    def __init__(self, caption_key: str, icon: FluentIcon, parent: QWidget | None = None) -> None:
        super().__init__(parent, padding=16, hoverable=True)
        row = QHBoxLayout()
        row.setSpacing(14)
        row.addWidget(IconBadge(icon, size=38), 0, Qt.AlignmentFlag.AlignVCenter)
        column = QVBoxLayout()
        column.setSpacing(0)
        self.value_label = Label(role="metric", text="—")
        self.caption_label = Label(caption_key, "caption", wrap=True)
        column.addWidget(self.value_label)
        column.addWidget(self.caption_label)
        row.addLayout(column, 1)
        self.content.addLayout(row)

    def set_value(self, value: str) -> None:
        self.value_label.setText(value)


class AnimatedNumber(Label):
    """Counts smoothly from the previous value to the new one."""

    def __init__(self, formatter: Any, role: str = "display") -> None:
        super().__init__(role=role)
        self._formatter = formatter
        self.target = 0.0
        self._animation = QVariantAnimation(self)
        self._animation.setDuration(700)
        self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._animation.valueChanged.connect(
            lambda value: self.setText(self._formatter(float(value)))
        )
        self.setText(formatter(0.0))

    def set_value(self, value: float, *, animated: bool = True) -> None:
        start = self.target
        self.target = float(value)
        self._animation.stop()
        if not animated or start == self.target or not self.isVisible():
            self.setText(self._formatter(self.target))
            return
        self._animation.setStartValue(start)
        self._animation.setEndValue(self.target)
        self._animation.start()


class EmptyState(QWidget):
    """Centered icon, title and hint for pages without data."""

    def __init__(
        self,
        icon: FluentIcon,
        title_key: str,
        body_key: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.setSpacing(SPACE_S)
        layout.addWidget(IconBadge(icon, size=64), 0, Qt.AlignmentFlag.AlignHCenter)
        title = Label(title_key, "heading")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        body = Label(body_key, "muted", wrap=True)
        body.setAlignment(Qt.AlignmentFlag.AlignCenter)
        body.setMinimumWidth(320)
        layout.addSpacing(SPACE_S)
        layout.addWidget(title)
        layout.addWidget(body, 0, Qt.AlignmentFlag.AlignHCenter)
