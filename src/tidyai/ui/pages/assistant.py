"""AI Assistant page — text-only advice grounded in an anonymized summary."""

from __future__ import annotations

from PySide6.QtWidgets import QWidget

from tidyai.core.container import Services
from tidyai.ui.widgets.page import PlaceholderPage


class AssistantPage(PlaceholderPage):
    def __init__(self, services: Services, parent: QWidget | None = None) -> None:
        super().__init__("assistant.title", "assistant.subtitle", "✦", parent=parent)
        self.services = services
