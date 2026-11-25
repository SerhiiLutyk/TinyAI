"""Table pieces of the disk page: coloured icons, share bars and breadcrumbs."""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import QModelIndex, QPersistentModelIndex, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QHBoxLayout,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QWidget,
)
from qfluentwidgets import FluentIcon, Theme, TransparentPushButton

from tidyai.analyzer import DiskNode
from tidyai.ui.theme import color
from tidyai.ui.widgets.cards import Label, clear_layout

FRACTION_ROLE = Qt.ItemDataRole.UserRole + 1
COLOR_ROLE = Qt.ItemDataRole.UserRole + 2
MAX_CRUMBS = 4

_icons: dict[tuple[str, str], QIcon] = {}


def kind_icon(glyph: FluentIcon, fill: str) -> QIcon:
    """A white glyph on a rounded square of the given colour."""
    key = (glyph.name, fill)
    if key not in _icons:
        pixmap = QPixmap(40, 40)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(fill))
        painter.drawRoundedRect(QRectF(0, 0, 40, 40), 11, 11)
        glyph.render(painter, QRectF(9, 9, 22, 22), Theme.DARK)
        painter.end()
        _icons[key] = QIcon(pixmap)
    return _icons[key]


class ShareDelegate(QStyledItemDelegate):
    """Draws a rounded bar and a percentage from the item's custom roles."""

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
    ) -> None:
        fraction = index.data(FRACTION_ROLE)
        if fraction is None:
            super().paint(painter, option, index)
            return
        fraction = max(0.0, min(1.0, float(fraction)))
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        area = QRectF(option.rect).adjusted(6, 0, -8, 0)  # type: ignore[attr-defined]
        track = QRectF(area.left(), area.center().y() - 4, area.width() - 46, 8)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(color("track")))
        painter.drawRoundedRect(track, 4, 4)
        if fraction > 0:
            filled = QRectF(track)
            filled.setWidth(max(8.0, track.width() * fraction))
            painter.setBrush(QColor(str(index.data(COLOR_ROLE) or color("accent"))))
            painter.drawRoundedRect(filled, 4, 4)
        painter.setPen(QColor(color("muted")))
        label = "<1%" if 0 < fraction < 0.01 else f"{fraction:.0%}"
        painter.drawText(area, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, label)
        painter.restore()


class Breadcrumbs(QWidget):
    """``C:\\ › Users › name``; every step except the last one is clickable."""

    chosen = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._row = QHBoxLayout(self)
        self._row.setContentsMargins(0, 0, 0, 0)
        self._row.setSpacing(2)
        self.nodes: list[DiskNode] = []

    def set_node(self, node: DiskNode | None, suffix: str = "") -> None:
        clear_layout(self._row)
        chain: list[DiskNode] = []
        while node is not None:
            chain.append(node)
            node = node.parent
        self.nodes = chain[::-1]
        shown: Sequence[DiskNode | None] = self.nodes
        if len(self.nodes) > MAX_CRUMBS:
            # Keep the start and the end; the middle collapses to an ellipsis.
            shown = [self.nodes[0], None, *self.nodes[-(MAX_CRUMBS - 1) :]]
        for position, item in enumerate(shown):
            if position:
                self._row.addWidget(Label(role="muted", text="›"))
            if item is None:
                self._row.addWidget(Label(role="muted", text="…"))
                continue
            name = item.name if len(item.name) <= 26 else f"{item.name[:24]}…"
            if item is self.nodes[-1]:
                current = Label(role="strong", text=name)
                current.setContentsMargins(8, 0, 4, 0)
                self._row.addWidget(current)
                continue
            button = TransparentPushButton(name)
            button.setToolTip(str(item.path))
            button.clicked.connect(lambda _=False, target=item: self.chosen.emit(target))
            self._row.addWidget(button)
        if suffix:
            self._row.addSpacing(8)
            self._row.addWidget(Label(role="muted", text=suffix))
        self._row.addStretch(1)
