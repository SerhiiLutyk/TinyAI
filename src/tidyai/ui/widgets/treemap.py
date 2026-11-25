"""Clickable treemap of one folder, in the spirit of WinDirStat."""

from __future__ import annotations

from PySide6.QtCore import QEvent, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QLinearGradient, QMouseEvent, QPainter, QPen
from PySide6.QtWidgets import QSizePolicy, QToolTip, QWidget

from tidyai.analyzer import DiskNode, Rect, squarify
from tidyai.core.i18n import tr
from tidyai.core.utils import format_bytes
from tidyai.ui.theme import color

MAX_TILES = 60
MAX_DEPTH = 5
_HEADER = 17.0
_PAD = 3.0
# Folders smaller than this on screen are drawn as one block.
_MIN_W, _MIN_H = 48.0, 40.0

_FOLDER = "#4C7BD9"
_OTHER = "#7C8798"
_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("#8B5CF6", (".mp4", ".mkv", ".avi", ".mov", ".mp3", ".flac", ".wav")),
    ("#EC4899", (".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".raw", ".psd")),
    ("#F97316", (".zip", ".rar", ".7z", ".tar", ".gz", ".iso", ".img")),
    ("#EF4444", (".exe", ".msi", ".dll", ".sys")),
    ("#14B8A6", (".gguf", ".safetensors", ".bin", ".dat", ".pak", ".db", ".vhdx")),
    ("#22C55E", (".doc", ".docx", ".pdf", ".txt", ".xlsx", ".pptx")),
    ("#EAB308", (".tmp", ".log", ".dmp", ".etl")),
)


def tile_color(node: DiskNode | None) -> str:
    if node is None:
        return _OTHER
    if node.is_dir:
        return _FOLDER
    for value, suffixes in _GROUPS:
        if node.extension in suffixes:
            return value
    return _OTHER


class TreemapWidget(QWidget):
    selected = Signal(object)
    opened = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.folder: DiskNode | None = None
        self.current: DiskNode | None = None
        #: ``(node or None for "everything else", size, rectangle)``
        self.tiles: list[tuple[DiskNode | None, int, Rect]] = []
        self.setMinimumHeight(220)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMouseTracking(True)

    def set_folder(self, folder: DiskNode | None) -> None:
        self.folder = folder
        self.current = None
        self._layout()
        self.update()

    def set_current(self, node: DiskNode | None) -> None:
        self.current = node
        self.update()

    def _layout(self) -> None:
        """Lay out the folder and, where there is room, the folders inside it."""
        self.tiles = []
        folder = self.folder
        if folder is None or folder.size <= 0:
            return
        bounds = Rect(0, 0, float(self.width()), float(self.height()))
        self._fill(folder, bounds, 1)

    def _fill(self, folder: DiskNode, bounds: Rect, depth: int) -> None:
        shown = [child for child in folder.children if child.size > 0][:MAX_TILES]
        entries: list[tuple[DiskNode | None, int]] = [(node, node.size) for node in shown]
        rest = folder.size - sum(node.size for node in shown)
        if rest > 0:
            entries.append((None, rest))
        entries.sort(key=lambda entry: -entry[1])
        rects = squarify([size for _, size in entries], bounds)
        for (node, size), rect in zip(entries, rects, strict=True):
            self.tiles.append((node, size, rect))
            if node is not None and self._expands(node, rect, depth):
                inner = Rect(
                    rect.x + _PAD,
                    rect.y + _HEADER,
                    rect.w - 2 * _PAD,
                    rect.h - _HEADER - _PAD,
                )
                self._fill(node, inner, depth + 1)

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

    def paintEvent(self, event: object) -> None:  # noqa: ARG002
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.tiles:
            painter.setPen(QColor(color("muted")))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, tr("analyzer.map_empty"))
            painter.end()
            return
        small = QFont(self.font())
        small.setPointSize(8)
        painter.setFont(small)
        parents = {node.parent for node, _, _ in self.tiles if node is not None}
        chosen_rect: QRectF | None = None
        # Parents come before their children, so children paint on top.
        for node, size, rect in self.tiles:
            area = QRectF(rect.x, rect.y, rect.w, rect.h).adjusted(1, 1, -1, -1)
            if area.width() <= 0 or area.height() <= 0:
                continue
            if node is not None and node is self.current:
                chosen_rect = area
            expanded = node is not None and node in parents
            base = QColor(tile_color(node))
            painter.setPen(Qt.PenStyle.NoPen)
            if expanded:
                frame = QColor(base)
                frame.setAlpha(55)
                painter.setBrush(frame)
            else:
                gradient = QLinearGradient(area.topLeft(), area.bottomRight())
                gradient.setColorAt(0.0, base.lighter(112))
                gradient.setColorAt(1.0, base.darker(118))
                painter.setBrush(gradient)
            painter.drawRoundedRect(area, 5, 5)
            name = tr("analyzer.other") if node is None else node.name
            if expanded:
                painter.setPen(QColor(color("text")))
                self._text(painter, area.adjusted(6, 1, -4, 0), f"{name}  {format_bytes(size)}")
            elif area.width() > 64 and area.height() > 30:
                painter.setPen(QColor("#FFFFFF"))
                inner = area.adjusted(6, 3, -5, -3)
                self._text(painter, inner, name)
                painter.drawText(inner, Qt.AlignmentFlag.AlignBottom, format_bytes(size))
        if chosen_rect is not None:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(color("text")), 3))
            painter.drawRoundedRect(chosen_rect, 5, 5)
        painter.end()

    @staticmethod
    def _text(painter: QPainter, area: QRectF, text: str) -> None:
        elided = painter.fontMetrics().elidedText(
            text, Qt.TextElideMode.ElideMiddle, int(area.width())
        )
        painter.drawText(area, Qt.AlignmentFlag.AlignTop, elided)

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
        if node is None:
            QToolTip.hideText()
            return
        text = f"{node.name}\n{format_bytes(node.size)}"
        QToolTip.showText(event.globalPosition().toPoint(), text, self)

    def leaveEvent(self, event: QEvent) -> None:  # noqa: ARG002
        QToolTip.hideText()
