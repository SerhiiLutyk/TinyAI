"""Shared page scaffolding: consistent padding, headers and scroll behaviour."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import BodyLabel, TitleLabel

from tidyai.core.i18n import tr
from tidyai.ui.theme import PAGE_PADDING, SPACE_L, SPACE_S, accent_text, subtle_text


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
        self._title_key = title_key
        self._subtitle_key = subtitle_key
        self.setObjectName(f"page_{title_key.replace('.', '_')}")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self._content = QWidget()
        self._content.setObjectName("pageContent")
        self._content.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self._content_layout = QVBoxLayout(self._content)
        self._content_layout.setContentsMargins(PAGE_PADDING, 28, PAGE_PADDING, 36)
        self._content_layout.setSpacing(SPACE_L)

        if scroll:
            scroll_area = QScrollArea()
            scroll_area.setObjectName("pageScroll")
            scroll_area.setWidgetResizable(True)
            scroll_area.setFrameShape(QFrame.Shape.NoFrame)
            scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            scroll_area.setStyleSheet(
                "QScrollArea { background: transparent; border: none; }"
                "QScrollArea > QWidget > QWidget { background: transparent; }"
            )
            scroll_area.viewport().setAutoFillBackground(False)
            scroll_area.setWidget(self._content)
            outer.addWidget(scroll_area)
        else:
            outer.addWidget(self._content, 1)

        # Header ---------------------------------------------------------
        header = QHBoxLayout()
        header.setSpacing(SPACE_L)
        titles = QVBoxLayout()
        titles.setSpacing(4)
        self.title_label = TitleLabel(tr(title_key))
        self.title_label.setStyleSheet("font-size: 28px; font-weight: 600;")
        titles.addWidget(self.title_label)
        if subtitle_key:
            self.subtitle_label = BodyLabel(tr(subtitle_key))
            self.subtitle_label.setStyleSheet(f"color: {subtle_text()}; font-size: 14px;")
            self.subtitle_label.setWordWrap(True)
            titles.addWidget(self.subtitle_label)
        header.addLayout(titles, 1)
        self.header_actions = QHBoxLayout()
        self.header_actions.setSpacing(SPACE_S)
        header.addLayout(self.header_actions, 0)
        self._content_layout.addLayout(header)

        self.body = QVBoxLayout()
        self.body.setSpacing(SPACE_L)
        self.body.setContentsMargins(0, 0, 0, 0)
        self._content_layout.addLayout(self.body, 1)

    # ------------------------------------------------------------------
    def add_header_action(self, widget: QWidget) -> None:
        self.header_actions.addWidget(widget)

    def add_body(self, widget: QWidget, stretch: int = 0) -> None:
        self.body.addWidget(widget, stretch)

    def retranslate(self) -> None:
        self.title_label.setText(tr(self._title_key))
        if self._subtitle_key and hasattr(self, "subtitle_label"):
            self.subtitle_label.setText(tr(self._subtitle_key))

    def on_shown(self) -> None:
        """Hook called every time the page becomes visible."""

    def set_status_text(self, text: str) -> None:
        if hasattr(self, "subtitle_label"):
            self.subtitle_label.setText(text)


class SectionTitle(QLabel):
    """Small accent-coloured section heading.

    ``qfluentwidgets.BodyLabel`` uses an overloaded ``__init__`` that dispatches
    on the first argument and re-enters ``self.__init__``; subclassing it with a
    custom constructor recurses.  A plain ``QLabel`` with an explicit style is
    simpler and behaves identically here.
    """

    def __init__(self, key: str, parent: QWidget | None = None) -> None:
        super().__init__(tr(key), parent)
        self.setStyleSheet(f"font-size: 16px; font-weight: 600; color: {accent_text()};")


class PlaceholderPage(Page):
    """Used during early phases and as a friendly empty state."""

    def __init__(
        self,
        title_key: str,
        subtitle_key: str,
        icon: str = "✦",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(title_key, subtitle_key, parent=parent)
        self._icon = icon
        wrapper = QWidget()
        layout = QVBoxLayout(wrapper)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.setSpacing(SPACE_S)
        glyph = BodyLabel(icon)
        glyph.setStyleSheet(f"font-size: 56px; color: {accent_text()};")
        glyph.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(glyph)
        note = BodyLabel(tr("common.loading"))
        note.setStyleSheet(f"color: {subtle_text()};")
        note.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(note)
        self.body.addWidget(wrapper, 1)
