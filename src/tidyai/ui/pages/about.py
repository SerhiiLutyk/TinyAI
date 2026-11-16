"""About page — version, credits and the safety promise."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget
from qfluentwidgets import BodyLabel, CaptionLabel, HyperlinkButton

from tidyai import __version__
from tidyai.core.container import Services
from tidyai.core.i18n import tr
from tidyai.ui.icons import brand_pixmap
from tidyai.ui.theme import subtle_text
from tidyai.ui.widgets.page import Page


class AboutPage(Page):
    def __init__(self, services: Services, parent: QWidget | None = None) -> None:
        super().__init__("about.title", None, parent=parent)
        self.services = services
        card = QWidget()
        layout = QHBoxLayout(card)
        layout.setContentsMargins(0, 8, 0, 8)
        layout.setSpacing(28)
        logo = QLabel()
        logo.setPixmap(brand_pixmap(112))
        logo.setFixedSize(112, 112)
        layout.addWidget(logo, 0, Qt.AlignmentFlag.AlignTop)
        right = QVBoxLayout()
        right.setSpacing(10)
        version = CaptionLabel(tr("app.version", version=__version__))
        version.setStyleSheet(f"color: {subtle_text()};")
        desc = BodyLabel(tr("about.description"))
        desc.setWordWrap(True)
        desc.setStyleSheet("font-size: 14px;")
        credits = BodyLabel(tr("about.credits"))
        credits.setWordWrap(True)
        credits.setStyleSheet(f"color: {subtle_text()};")
        built = CaptionLabel(tr("about.built_with"))
        built.setStyleSheet(f"color: {subtle_text()};")
        right.addWidget(version)
        right.addWidget(desc)
        right.addWidget(built)
        right.addWidget(credits)
        right.addWidget(HyperlinkButton("https://github.com/", text="GitHub"))
        layout.addLayout(right, 1)
        self.body.addWidget(card)
        self.body.addStretch(1)
