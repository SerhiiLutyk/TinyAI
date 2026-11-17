"""Reusable Fluent cards, icon badges and stat tiles."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget
from qfluentwidgets import BodyLabel, CaptionLabel, StrongBodyLabel

from tidyai.core.i18n import tr
from tidyai.ui.theme import (
    RADIUS_M,
    RISK_COLORS,
    RISK_ICONS,
    SPACE_M,
    SPACE_S,
    accent_text,
    card_background,
    card_border,
    subtle_text,
)
from tidyai.ui.widgets.charts import MiniBar


class GlassCard(QFrame):
    """Rounded translucent card with a subtle hover highlight."""

    def __init__(self, parent: QWidget | None = None, *, padding: int = SPACE_M) -> None:
        super().__init__(parent)
        self.setObjectName("glassCard")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._hovered = False
        self.setStyleSheet(self._style())
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(padding, padding, padding, padding)
        self._layout.setSpacing(SPACE_S)

    def _style(self) -> str:
        border = "rgba(18, 181, 166, 0.45)" if self._hovered else card_border()
        return (
            "QFrame#glassCard {"
            f"background-color: {card_background()};"
            f"border: 1px solid {border};"
            f"border-radius: {RADIUS_M}px;"
            "}"
        )

    def enterEvent(self, event: object) -> None:  # noqa: ARG002
        self._hovered = True
        self.setStyleSheet(self._style())

    def leaveEvent(self, event: object) -> None:  # noqa: ARG002
        self._hovered = False
        self.setStyleSheet(self._style())

    @property
    def content(self) -> QVBoxLayout:
        return self._layout


class RiskBadge(QLabel):
    """Small coloured pill used for Safe / Review / Keep verdicts."""

    def __init__(self, risk: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.set_risk(risk)

    def set_risk(self, risk: str) -> None:
        value = getattr(risk, "value", str(risk))
        color = RISK_COLORS.get(value, "#8A949E")
        icon = RISK_ICONS.get(value, "•")
        self.setText(f"{icon} {tr(f'risk.{value}')}")
        self.setToolTip(tr(f"risk.{value}_desc"))
        self.setStyleSheet(
            "QLabel {"
            f"color: {color};"
            f"background-color: {color}22;"
            f"border: 1px solid {color}55;"
            "border-radius: 9px;"
            "padding: 2px 9px;"
            "font-size: 11px;"
            "font-weight: 600;"
            "}"
        )


class IconBadge(QLabel):
    def __init__(self, glyph: str, parent: QWidget | None = None, *, size: int = 38) -> None:
        super().__init__(glyph, parent)
        self.setObjectName("iconBadge")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setFixedSize(size, size)
        self.setStyleSheet(
            "QLabel#iconBadge {"
            "background-color: rgba(18, 181, 166, 0.14);"
            f"color: {accent_text()};"
            "border-radius: 10px;"
            "font-size: 18px;"
            "}"
        )


class InfoCard(GlassCard):
    """Icon + caption + prominent value + supporting detail (+ optional bar)."""

    def __init__(
        self,
        title_key: str,
        glyph: str,
        *,
        parent: QWidget | None = None,
        min_height: int = 128,
    ) -> None:
        super().__init__(parent)
        self.setMinimumHeight(min_height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        header = QHBoxLayout()
        header.setSpacing(10)
        self.badge = IconBadge(glyph)
        header.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignTop)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        self.caption = CaptionLabel(tr(title_key))
        self.caption.setStyleSheet(f"color: {subtle_text()};")
        self.title_value = BodyLabel("—")
        self.title_value.setStyleSheet("font-size: 15px; font-weight: 600;")
        self.title_value.setWordWrap(True)
        titles.addWidget(self.caption)
        titles.addWidget(self.title_value)
        header.addLayout(titles, 1)
        self.content.addLayout(header)

        self.detail = CaptionLabel("")
        self.detail.setStyleSheet(f"color: {subtle_text()};")
        self.detail.setWordWrap(True)
        self.content.addWidget(self.detail)

        self.bar = MiniBar()
        self.bar.setVisible(False)
        self.content.addWidget(self.bar)
        self.content.addStretch(1)

    def set_value(self, value: str, detail: str = "") -> None:
        self.title_value.setText(value)
        self.detail.setText(detail)
        self.detail.setVisible(bool(detail))

    def set_bar(self, fraction: float, color: str | None = None) -> None:
        self.bar.setVisible(True)
        self.bar.set_fraction(fraction, color)


class StatTile(GlassCard):
    """Compact KPI: icon, value, caption, optional trend text."""

    def __init__(
        self,
        caption_key: str,
        glyph: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent, padding=18)
        row = QHBoxLayout()
        row.setSpacing(12)
        row.addWidget(IconBadge(glyph, size=34), 0, Qt.AlignmentFlag.AlignTop)
        column = QVBoxLayout()
        column.setSpacing(0)
        self.value_label = StrongBodyLabel("—")
        self.value_label.setStyleSheet("font-size: 22px; font-weight: 600;")
        self.caption_label = CaptionLabel(tr(caption_key))
        self.caption_label.setStyleSheet(f"color: {subtle_text()};")
        column.addWidget(self.value_label)
        column.addWidget(self.caption_label)
        row.addLayout(column, 1)
        self.content.addLayout(row)

    def set_value(self, value: str) -> None:
        self.value_label.setText(value)


class ListRow(QWidget):
    """A label/value row used inside cards (disks, disks health, etc.)."""

    def __init__(self, label: str, value: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SPACE_S)
        self.label = CaptionLabel(label)
        self.label.setStyleSheet(f"color: {subtle_text()};")
        self.value = CaptionLabel(value)
        self.value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(self.label, 1)
        layout.addWidget(self.value, 0)
        self.setCursor(QCursor(Qt.CursorShape.ArrowCursor))


def section_header(title_key: str) -> QWidget:
    container = QWidget()
    layout = QHBoxLayout(container)
    layout.setContentsMargins(0, SPACE_S, 0, 0)
    label = BodyLabel(tr(title_key))
    label.setStyleSheet("font-size: 16px; font-weight: 600;")
    layout.addWidget(label)
    layout.addStretch(1)
    return container
