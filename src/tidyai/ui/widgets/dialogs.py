"""Confirmation dialogs that cannot be accepted by accident."""

from __future__ import annotations

from PySide6.QtWidgets import QWidget
from qfluentwidgets import LineEdit, MessageBoxBase

from tidyai.core.i18n import tr
from tidyai.ui.widgets.cards import Label

CONFIRM_WORD = "DELETE"


class TypedConfirmDialog(MessageBoxBase):
    """The accept button stays disabled until the word ``DELETE`` is typed."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.viewLayout.addWidget(Label("dialog.permanent_title", "heading"))
        body = Label("dialog.permanent_body", "muted", wrap=True)
        self.viewLayout.addWidget(body)
        self.edit = LineEdit()
        self.edit.setPlaceholderText(tr("dialog.permanent_placeholder"))
        self.edit.textChanged.connect(self._check)
        self.viewLayout.addWidget(self.edit)
        self.yesButton.setText(tr("common.delete"))
        self.cancelButton.setText(tr("common.cancel"))
        self.yesButton.setEnabled(False)
        self.widget.setMinimumWidth(440)

    def _check(self, text: str) -> None:
        self.yesButton.setEnabled(text.strip() == CONFIRM_WORD)

    def validate(self) -> bool:
        return self.edit.text().strip() == CONFIRM_WORD


def confirm_permanent(parent: QWidget) -> bool:
    return bool(TypedConfirmDialog(parent).exec())
