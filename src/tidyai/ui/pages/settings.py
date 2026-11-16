"""Settings page — providers, privacy, safety and appearance."""

from __future__ import annotations

from PySide6.QtWidgets import QWidget

from tidyai.core.container import Services
from tidyai.ui.widgets.page import Page


class SettingsPage(Page):
    def __init__(self, services: Services, parent: QWidget | None = None) -> None:
        super().__init__("settings.title", "settings.subtitle", parent=parent)
        self.services = services
