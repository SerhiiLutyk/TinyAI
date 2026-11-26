"""The "run as administrator" button, replaced by a badge once elevated."""

from __future__ import annotations

from PySide6.QtWidgets import QApplication, QHBoxLayout, QWidget
from qfluentwidgets import FluentIcon, MessageBox, PushButton

from tidyai.core.container import Services
from tidyai.core.elevation import relaunch_as_admin
from tidyai.core.i18n import tr
from tidyai.safety import is_admin
from tidyai.ui.widgets.cards import Pill, translated


class AdminButton(QWidget):
    def __init__(self, services: Services, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.services = services
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.elevated = bool((services.admin_checker or is_admin)())
        self.button = translated(PushButton(FluentIcon.CERTIFICATE, ""), "admin.request")
        self.button.setMinimumHeight(36)
        self.button.setToolTip(tr("admin.hint"))
        self.button.clicked.connect(self.request)
        self.badge = Pill(tr("admin.active"), "safe")
        self.badge.setProperty("i18n", "admin.active")
        self.badge.setToolTip(tr("admin.active_hint"))
        layout.addWidget(self.button)
        layout.addWidget(self.badge)
        self.button.setVisible(not self.elevated)
        self.badge.setVisible(self.elevated)

    def request(self) -> None:
        window = self.window()
        busy = getattr(window, "is_busy", None)
        if callable(busy) and busy():
            MessageBox(tr("admin.request"), tr("admin.busy"), window).exec()
            return
        if not MessageBox(tr("admin.request"), tr("admin.confirm"), window).exec():
            return
        launcher = self.services.elevator or relaunch_as_admin
        if not launcher():
            MessageBox(tr("admin.request"), tr("admin.refused"), window).exec()
            return
        # The elevated copy waits until this one is gone.
        allow_exit = getattr(window, "allow_exit", None)
        if callable(allow_exit):
            allow_exit()
        window.close()
        app = QApplication.instance()
        if app is not None and self.services.elevator is None:
            app.quit()
