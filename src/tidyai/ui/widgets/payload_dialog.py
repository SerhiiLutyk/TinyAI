"""Transparency dialog: show the exact prompt before it leaves the machine.

The dialog is deliberately read-only.  It exists so a user (or a course
examiner) can verify that only anonymised metadata is sent, and it is the same
prompt object the provider will receive — not a reconstruction.
"""

from __future__ import annotations

import json

from PySide6.QtGui import QFontDatabase, QGuiApplication
from PySide6.QtWidgets import QDialog, QHBoxLayout, QPlainTextEdit, QVBoxLayout, QWidget
from qfluentwidgets import BodyLabel, CaptionLabel, CheckBox, PrimaryPushButton, PushButton

from tidyai.ai.prompt import Prompt
from tidyai.core.container import Services
from tidyai.core.i18n import tr
from tidyai.ui.theme import SPACE_S, color, subtle_text


def _pretty(text: str) -> str:
    """Pretty-print a JSON payload; leave free-form text untouched."""
    try:
        parsed = json.loads(text)
    except ValueError:
        return text
    return json.dumps(parsed, ensure_ascii=False, indent=2)


class PayloadPreviewDialog(QDialog):
    """Shows the system prompt and the user-data payload verbatim."""

    def __init__(self, prompt: Prompt, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("ai.payload_title"))
        self.setMinimumSize(720, 560)
        self.prompt = prompt
        self.setStyleSheet(
            f"QDialog {{ background: {color('bg')}; }}"
            f"QLabel {{ color: {color('text')}; }}"
            f"QPlainTextEdit {{ background: {color('surface')}; color: {color('text')};"
            f" border: 1px solid {color('border')}; border-radius: 10px; padding: 8px; }}"
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(SPACE_S)

        title = BodyLabel(tr("ai.payload_title"))
        title.setStyleSheet("font-size: 18px; font-weight: 600;")
        layout.addWidget(title)
        hint = CaptionLabel(tr("ai.payload_hint"))
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color: {subtle_text()};")
        layout.addWidget(hint)

        mono = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        mono.setPointSize(9)

        layout.addWidget(self._section(tr("ai.payload_system")))
        self.system_view = QPlainTextEdit(prompt.system)
        self.system_view.setReadOnly(True)
        self.system_view.setFont(mono)
        self.system_view.setMinimumHeight(150)
        layout.addWidget(self.system_view, 1)

        layout.addWidget(self._section(tr("ai.payload_data")))
        self.data_view = QPlainTextEdit(_pretty(prompt.user))
        self.data_view.setReadOnly(True)
        self.data_view.setFont(mono)
        self.data_view.setMinimumHeight(220)
        layout.addWidget(self.data_view, 2)

        #: Shown only when the dialog interrupts a request.
        self.never_again = CheckBox(tr("ai.payload_never"))
        self.never_again.setVisible(False)
        layout.addWidget(self.never_again)

        buttons = QHBoxLayout()
        buttons.setSpacing(SPACE_S)
        self.copy_button = PushButton(tr("ai.payload_copy"))
        self.copy_button.clicked.connect(self._copy)
        self.cancel_button = PushButton(tr("common.cancel"))
        self.cancel_button.clicked.connect(self.reject)
        self.send_button = PrimaryPushButton(tr("ai.payload_send"))
        self.send_button.clicked.connect(self.accept)
        buttons.addWidget(self.copy_button)
        buttons.addStretch(1)
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.send_button)
        layout.addLayout(buttons)

    def _section(self, text: str) -> CaptionLabel:
        label = CaptionLabel(text)
        label.setStyleSheet(f"color: {subtle_text()}; font-weight: 600;")
        return label

    def _copy(self) -> None:
        clipboard = QGuiApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(f"{self.prompt.system}\n\n{self.prompt.user}")
            self.copy_button.setText(tr("ai.payload_copied"))

    def payload_json(self) -> str:
        """The compact user-data string that is actually transmitted."""
        return self.prompt.user


def confirm_payload(
    prompt: Prompt, parent: QWidget | None = None, services: Services | None = None
) -> bool:
    """Show the preview; ``True`` when the user allows the request."""
    dialog = PayloadPreviewDialog(prompt, parent)
    dialog.never_again.setVisible(services is not None)
    try:
        allowed = dialog.exec() == QDialog.DialogCode.Accepted
        if allowed and services is not None and dialog.never_again.isChecked():
            services.config.llm.always_preview = False
            services.save()
        return allowed
    finally:
        dialog.deleteLater()
