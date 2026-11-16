"""Cleaner page — scan, review, dry-run and execute safe cleanup."""

from __future__ import annotations

from PySide6.QtWidgets import QWidget

from tidyai.core.container import Services
from tidyai.ui.widgets.page import PlaceholderPage


class CleanerPage(PlaceholderPage):
    def __init__(self, services: Services, parent: QWidget | None = None) -> None:
        super().__init__("cleaner.title", "cleaner.subtitle", "◌", parent=parent)
        self.services = services
