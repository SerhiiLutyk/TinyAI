"""About page — version, credits and the safety promise."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget
from qfluentwidgets import FluentIcon

from tidyai import __version__
from tidyai.core.container import Services
from tidyai.core.i18n import tr
from tidyai.ui.icons import brand_pixmap
from tidyai.ui.theme import SPACE_M
from tidyai.ui.widgets.cards import Card, IconBadge, Label
from tidyai.ui.widgets.page import Page


class AboutPage(Page):
    def __init__(self, services: Services, parent: QWidget | None = None) -> None:
        super().__init__("about.title", None, max_width=980, parent=parent)
        self.services = services
        card = Card(padding=28)
        layout = QHBoxLayout()
        layout.setSpacing(28)
        card.content.addLayout(layout)
        logo = QLabel()
        logo.setPixmap(brand_pixmap(112))
        logo.setFixedSize(112, 112)
        layout.addWidget(logo, 0, Qt.AlignmentFlag.AlignTop)
        right = QVBoxLayout()
        right.setSpacing(10)
        version = Label(role="caption", text=tr("app.version", version=__version__))
        right.addWidget(version)
        right.addWidget(Label("about.description", "body", wrap=True))
        right.addWidget(Label("about.built_with", "caption", wrap=True))
        right.addWidget(Label("about.credits", "muted", wrap=True))
        right.addWidget(Label("about.license", "caption"))
        right.addWidget(Label("about.shortcuts", "caption", wrap=True))
        layout.addLayout(right, 1)
        self.body.addWidget(card)
        promises = QHBoxLayout()
        promises.setSpacing(SPACE_M)
        for icon, key in (
            (FluentIcon.CERTIFICATE, "safety"),
            (FluentIcon.HIDE, "privacy"),
            (FluentIcon.HISTORY, "undo"),
        ):
            tile = Card(padding=20, hoverable=True)
            tile.content.addWidget(IconBadge(icon))
            tile.content.addWidget(Label(f"about.{key}_title", "heading", wrap=True))
            tile.content.addWidget(Label(f"about.{key}_body", "muted", wrap=True))
            tile.content.addStretch(1)
            promises.addWidget(tile, 1)
        self.body.addLayout(promises)
        self.body.addStretch(1)
