"""Clickable nested treemap of a folder, in the spirit of WinDirStat.

Every top-level entry of the shown folder gets its own colour and everything
inside it uses shades of that colour, so the structure is readable at a glance.
The map is painted once into a pixmap; hovering only draws an outline on top.
"""

from __future__ import annotations

from typing import Final

from PySide6.QtCore import QEvent, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import QSizePolicy, QToolTip, QWidget

from tidyai.analyzer import DiskNode, Rect, squarify
from tidyai.core.i18n import tr
from tidyai.core.utils import format_bytes
from tidyai.ui.theme import color

MAX_TILES = 60
MAX_DEPTH = 6
_HEADER = 19.0
_PAD = 3.0
#: Share of its folder from which a sub-folder does not claim a colour.
DOMINANT = 0.75
# Folders smaller than this on screen are drawn as one block.
_MIN_W, _MIN_H = 46.0, 42.0

OTHER_COLOR: Final = "#6B7688"
#: Colours of the entries of the shown folder, largest first.
BRANCH_COLORS: Final[tuple[str, ...]] = (
    "#4F7CF0",
    "#9A63E8",
    "#E0609A",
    "#F0883A",
    "#D6A92B",
    "#35B56A",
    "#1FAFB8",
    "#E35D5D",
    "#6C6FE0",
    "#87A83A",
    "#C463C9",
    "#2F94D6",
)
_TYPES: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    ("#9A63E8", (".mp4", ".mkv", ".avi", ".mov", ".mp3", ".flac", ".wav")),
    ("#E0609A", (".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".raw", ".psd")),
    ("#F0883A", (".zip", ".rar", ".7z", ".tar", ".gz", ".iso", ".img")),
    ("#E35D5D", (".exe", ".msi", ".dll", ".sys")),
    ("#1FAFB8", (".gguf", ".safetensors", ".bin", ".dat", ".pak", ".db", ".vhdx")),
    ("#35B56A", (".doc", ".docx", ".pdf", ".txt", ".xlsx", ".pptx")),
    ("#D6A92B", (".tmp", ".log", ".dmp", ".etl")),
)


def branch_color(index: int) -> str:
    return BRANCH_COLORS[index] if 0 <= index < len(BRANCH_COLORS) else OTHER_COLOR


def type_color(extension: str) -> str:
    for value, suffixes in _TYPES:
        if extension in suffixes:
            return value
    return OTHER_COLOR


class TreemapWidget(QWidget):
    selected = Signal(object)
    opened = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.folder: DiskNode | None = None
        self.current: DiskNode | None = None
        self._hovered: DiskNode | None = None
        #: ``(node or None for "everything else", size, rectangle)``
        self.tiles: list[tuple[DiskNode | None, int, Rect]] = []
        #: ``(branch colour, depth, has children drawn inside)`` for each tile.
        self._styles: list[tuple[str, int, bool]] = []
        self._cache: QPixmap | None = None
        self._cache_theme = ""
        self.setMinimumHeight(220)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_folder(self, folder: DiskNode | None) -> None:
        self.folder = folder
        self.current = None
        self._hovered = None
        self._layout()
        self.update()

    def set_current(self, node: DiskNode | None) -> None:
        self.current = node
        self.update()

    def color_of(self, node: DiskNode) -> str:
        """The branch colour a node is drawn with."""
        for (tile, _, _), (base, _, _) in zip(self.tiles, self._styles, strict=True):
            if tile is node:
                return base
        return OTHER_COLOR

    # -- layout -------------------------------------------------------------
    def _layout(self) -> None:
        """Lay out the folder and, where there is room, the folders inside it."""
        self.tiles = []
        self._styles = []
        self._cache = None
        folder = self.folder
        if folder is None or folder.size <= 0:
            return
        bounds = Rect(0, 0, float(self.width()), float(self.height()))
        self._fill(folder, bounds, 1, "")

    def _fill(self, folder: DiskNode, bounds: Rect, depth: int, inherited: str) -> None:
        shown = [child for child in folder.children if child.size > 0][:MAX_TILES]
        entries: list[tuple[DiskNode | None, int]] = [(node, node.size) for node in shown]
        rest = folder.size - sum(node.size for node in shown)
        if rest > 0:
            entries.append((None, rest))
        entries.sort(key=lambda entry: -entry[1])
        rects = squarify([size for _, size in entries], bounds)
        order = 0
        for (node, size), rect in zip(entries, rects, strict=True):
            if node is None:
                base = inherited or OTHER_COLOR
            else:
                base = inherited or branch_color(order)
                order += 1
            expands = node is not None and self._expands(node, rect, depth)
            # One giant sub-folder would paint the whole map in a single colour,
            # so its children get colours of their own instead.
            dominant = expands and not inherited and size > DOMINANT * folder.size
            if dominant:
                base = OTHER_COLOR
            self.tiles.append((node, size, rect))
            self._styles.append((base, depth, expands))
            if node is not None and expands:
                inner = Rect(
                    rect.x + _PAD,
                    rect.y + _HEADER,
                    rect.w - 2 * _PAD,
                    rect.h - _HEADER - _PAD,
                )
                self._fill(node, inner, depth + 1, "" if dominant else base)

    @staticmethod
    def _expands(node: DiskNode, rect: Rect, depth: int) -> bool:
        return (
            node.is_dir
            and depth < MAX_DEPTH
            and rect.w >= _MIN_W
            and rect.h >= _MIN_H
            and bool(node.children)
        )

    def resizeEvent(self, event: object) -> None:  # noqa: ARG002 - Qt API
        self._layout()

    # -- painting -------------------------------------------------------------
    def _render(self) -> QPixmap:
        ratio = self.devicePixelRatioF()
        pixmap = QPixmap(int(self.width() * ratio), int(self.height() * ratio))
        pixmap.setDevicePixelRatio(ratio)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        title = QFont(self.font())
        title.setPointSize(8)
        title.setWeight(QFont.Weight.DemiBold)
        small = QFont(self.font())
        small.setPointSize(8)
        surface = QColor(color("surface"))
        for (node, size, rect), (base, depth, expanded) in zip(
            self.tiles, self._styles, strict=True
        ):
            area = QRectF(rect.x, rect.y, rect.w, rect.h).adjusted(1, 1, -1, -1)
            if area.width() <= 0 or area.height() <= 0:
                continue
            radius = 7.0 if depth == 1 else 5.0
            tone = QColor(base if node is not None else OTHER_COLOR)
            name = tr("analyzer.other") if node is None else node.name
            painter.setPen(Qt.PenStyle.NoPen)
            if expanded:
                # A frame: the branch colour blended into the card background.
                painter.setBrush(_mix(tone, surface, min(0.62, 0.30 + 0.07 * depth)))
                painter.drawRoundedRect(area, radius, radius)
                painter.setPen(QColor(color("text")))
                painter.setFont(title)
                _text(
                    painter,
                    area.adjusted(7, 2, -5, 0),
                    f"{name}  ·  {format_bytes(size)}",
                )
                continue
            # A block: soft "cushion" lit from the top left, lighter when deeper.
            fill = tone.lighter(100 + 4 * (depth - 1))
            gradient = QLinearGradient(area.topLeft(), area.bottomRight())
            gradient.setColorAt(0.0, fill.lighter(114))
            gradient.setColorAt(1.0, fill.darker(128))
            painter.setBrush(gradient)
            painter.drawRoundedRect(area, radius, radius)
            if area.width() > 58 and area.height() > 28:
                inner = area.adjusted(7, 4, -6, -4)
                painter.setPen(QColor(255, 255, 255, 245))
                painter.setFont(title)
                _text(painter, inner, name)
                if area.height() > 44:
                    painter.setPen(QColor(255, 255, 255, 190))
                    painter.setFont(small)
                    painter.drawText(inner, Qt.AlignmentFlag.AlignBottom, format_bytes(size))
        painter.end()
        return pixmap

    def paintEvent(self, event: object) -> None:  # noqa: ARG002
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.tiles:
            painter.setPen(QColor(color("muted")))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, tr("analyzer.map_empty"))
            painter.end()
            return
        theme = color("surface") + color("text")
        if self._cache is None or self._cache_theme != theme:
            self._cache = self._render()
            self._cache_theme = theme
        painter.drawPixmap(0, 0, self._cache)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for node, width, alpha in ((self._hovered, 1.5, 150), (self.current, 3.0, 255)):
            if node is None:
                continue
            for tile, _, rect in self.tiles:
                if tile is node:
                    outline = QColor(color("text"))
                    outline.setAlpha(alpha)
                    painter.setPen(QPen(outline, width))
                    area = QRectF(rect.x, rect.y, rect.w, rect.h).adjusted(1.5, 1.5, -1.5, -1.5)
                    painter.drawRoundedRect(area, 6, 6)
                    break
        painter.end()

    # -- pointer --------------------------------------------------------------
    def tile_at(self, x: float, y: float) -> DiskNode | None:
        """The most deeply nested item under the pointer."""
        found = None
        for node, _, rect in self.tiles:
            if node is not None and rect.contains(x, y):
                found = node
        return found

    def mousePressEvent(self, event: QMouseEvent) -> None:
        node = self.tile_at(event.position().x(), event.position().y())
        if node is not None:
            self.set_current(node)
            self.selected.emit(node)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        node = self.tile_at(event.position().x(), event.position().y())
        if node is None:
            return
        target = node if node.is_dir else node.parent
        if target is not None and target is not self.folder:
            self.opened.emit(target)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        node = self.tile_at(event.position().x(), event.position().y())
        if node is not self._hovered:
            self._hovered = node
            self.update()
        if node is None:
            QToolTip.hideText()
            return
        text = f"{node.name}\n{format_bytes(node.size)}"
        QToolTip.showText(event.globalPosition().toPoint(), text, self)

    def leaveEvent(self, event: QEvent) -> None:  # noqa: ARG002
        self._hovered = None
        self.update()
        QToolTip.hideText()


def _mix(front: QColor, back: QColor, amount: float) -> QColor:
    """``amount`` of ``front`` over ``back``."""
    return QColor(
        int(front.red() * amount + back.red() * (1 - amount)),
        int(front.green() * amount + back.green() * (1 - amount)),
        int(front.blue() * amount + back.blue() * (1 - amount)),
    )


def _text(painter: QPainter, area: QRectF, text: str) -> None:
    elided = painter.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, int(area.width()))
    painter.drawText(area, Qt.AlignmentFlag.AlignTop, elided)
