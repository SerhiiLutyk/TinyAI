"""Shared page scaffolding: consistent padding, headers, scrolling and toasts."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import InfoBar, InfoBarPosition

from tidyai.core.i18n import tr
from tidyai.ui.theme import PAGE_PADDING, SPACE_L, SPACE_S
from tidyai.ui.widgets.cards import Label, retranslate_tree


class Page(QWidget):
    """Base class for all top-level pages.

    Provides a scrollable body, a title/subtitle header and an action slot on
    the right side of the header.  Pages only need to add widgets to
    ``self.body``.
    """

    def __init__(
        self,
        title_key: str,
        subtitle_key: str | None = None,
        *,
        scroll: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName(f"page_{title_key.replace('.', '_')}")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self._content = QWidget()
        self._content.setObjectName("pageContent")
        content_layout = QVBoxLayout(self._content)
        content_layout.setContentsMargins(PAGE_PADDING, 20, PAGE_PADDING, 28)
        content_layout.setSpacing(SPACE_L)

        if scroll:
            area = QScrollArea()
            area.setObjectName("pageScroll")
            area.setWidgetResizable(True)
            area.setFrameShape(QFrame.Shape.NoFrame)
            area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            area.viewport().setAutoFillBackground(False)
            area.setWidget(self._content)
            self._content.setAutoFillBackground(False)
            outer.addWidget(area)
        else:
            outer.addWidget(self._content, 1)

        header = QHBoxLayout()
        header.setSpacing(SPACE_L)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        self.title_label = Label(title_key, "title")
        titles.addWidget(self.title_label)
        if subtitle_key:
            self.subtitle_label = Label(subtitle_key, "muted", wrap=True)
            titles.addWidget(self.subtitle_label)
        header.addLayout(titles, 1)
        self.header_actions = QHBoxLayout()
        self.header_actions.setSpacing(SPACE_S)
        header.addLayout(self.header_actions, 0)
        content_layout.addLayout(header)

        self.body = QVBoxLayout()
        self.body.setSpacing(SPACE_L)
        self.body.setContentsMargins(0, 0, 0, 0)
        content_layout.addLayout(self.body, 1)

    # ------------------------------------------------------------------
    def add_header_action(self, widget: QWidget) -> None:
        self.header_actions.addWidget(widget, 0, Qt.AlignmentFlag.AlignBottom)

    def retranslate(self) -> None:
        retranslate_tree(self)

    def on_shown(self) -> None:
        """Hook called every time the page becomes visible."""

    def info(self, level: str, message: str, *, title: str = "") -> None:
        """Toast notification: ``success``, ``info``, ``warning`` or ``error``."""
        factory = {
            "success": (InfoBar.success, "common.success"),
            "info": (InfoBar.info, "common.details"),
            "warning": (InfoBar.warning, "common.warning"),
            "error": (InfoBar.error, "common.error"),
        }
        show, key = factory.get(level, factory["info"])
        show(
            title=title or tr(key),
            content=message,
            parent=self.window(),
            position=InfoBarPosition.TOP_RIGHT,
            duration=5000,
        )
