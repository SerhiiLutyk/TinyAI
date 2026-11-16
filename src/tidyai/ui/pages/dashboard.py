"""Dashboard page — live system health and hardware overview."""

from __future__ import annotations

from PySide6.QtWidgets import QWidget

from tidyai.core.container import Services
from tidyai.ui.widgets.page import PlaceholderPage


class DashboardPage(PlaceholderPage):
    def __init__(self, services: Services, parent: QWidget | None = None) -> None:
        super().__init__("dashboard.title", "dashboard.subtitle", "◈", parent=parent)
        self.services = services
