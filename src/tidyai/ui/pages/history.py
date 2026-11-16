"""History page — scans, cleanup/optimizer actions, undo and audit trail."""

from __future__ import annotations

from PySide6.QtWidgets import QWidget

from tidyai.core.container import Services
from tidyai.ui.widgets.page import PlaceholderPage


class HistoryPage(PlaceholderPage):
    def __init__(self, services: Services, parent: QWidget | None = None) -> None:
        super().__init__("history.title", "history.subtitle", "☷", parent=parent)
        self.services = services
