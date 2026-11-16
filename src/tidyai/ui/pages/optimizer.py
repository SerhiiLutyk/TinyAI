"""Optimizer page — startup entries and power plans."""

from __future__ import annotations

from PySide6.QtWidgets import QWidget

from tidyai.core.container import Services
from tidyai.ui.widgets.page import PlaceholderPage


class OptimizerPage(PlaceholderPage):
    def __init__(self, services: Services, parent: QWidget | None = None) -> None:
        super().__init__("optimizer.title", "optimizer.subtitle", "⚡", parent=parent)
        self.services = services
