"""One file at a time: the user says what to do with it, the model learns."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QHBoxLayout, QWidget
from qfluentwidgets import FluentIcon, MessageBoxBase, PushButton

from tidyai.core.db import Database
from tidyai.core.i18n import tr
from tidyai.core.utils import format_bytes, open_in_explorer
from tidyai.ml.labeling import Candidate
from tidyai.ui.widgets.cards import Label, translated

#: ``(verdict, text key, icon)``; the number keys follow this order.
ANSWERS = (
    ("keep", "decision.keep", FluentIcon.PIN),
    ("review", "decision.review", FluentIcon.QUESTION),
    ("safe", "decision.safe", FluentIcon.ACCEPT),
    (None, "label.skip", FluentIcon.CHEVRON_RIGHT),
)


class LabelingDialog(MessageBoxBase):
    def __init__(self, db: Database, items: Sequence[Candidate], parent: QWidget) -> None:
        super().__init__(parent)
        self.db = db
        self.items = list(items)
        self.position = 0
        self.saved = 0
        self.progress = Label(role="caption")
        self.name = Label(role="heading", wrap=True)
        self.path = Label(role="muted", wrap=True)
        self.path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.viewLayout.addWidget(Label("label.title", "strong"))
        self.viewLayout.addWidget(Label("label.hint", "caption", wrap=True))
        self.viewLayout.addSpacing(8)
        for widget in (self.progress, self.name, self.path):
            self.viewLayout.addWidget(widget)
        self.open_button = translated(PushButton(FluentIcon.FOLDER, ""), "common.open_in_explorer")
        self.open_button.clicked.connect(self.open_current)
        self.viewLayout.addWidget(self.open_button, 0, Qt.AlignmentFlag.AlignLeft)
        row = QHBoxLayout()
        self.buttons: dict[str | None, PushButton] = {}
        for number, (verdict, key, icon) in enumerate(ANSWERS, start=1):
            button = PushButton(icon, f"{number}  {tr(key)}")
            button.clicked.connect(lambda _=False, value=verdict: self.answer(value))
            shortcut = QShortcut(QKeySequence(str(number)), self)
            shortcut.activated.connect(lambda value=verdict: self.answer(value))
            row.addWidget(button)
            self.buttons[verdict] = button
        self.viewLayout.addLayout(row)
        self.yesButton.hide()
        self.cancelButton.setText(tr("label.close"))
        self.widget.setMinimumWidth(720)
        self._show()

    @property
    def current(self) -> Candidate | None:
        return self.items[self.position] if self.position < len(self.items) else None

    def answer(self, verdict: str | None) -> None:
        item = self.current
        if item is None:
            return
        if verdict is not None:
            self.db.set_decision(
                item.path, verdict, size_bytes=item.size_bytes, rule_risk=item.rule
            )
            self.saved += 1
        self.position += 1
        self._show()

    def open_current(self) -> None:
        if self.current is not None:
            open_in_explorer(Path(self.current.path).parent)

    def _show(self) -> None:
        item = self.current
        self.progress.setText(
            tr(
                "label.progress",
                number=min(self.position + 1, len(self.items)),
                total=len(self.items),
                saved=self.saved,
            )
        )
        if item is None:
            self.name.setText(tr("label.done"))
            self.path.setText("")
        else:
            self.name.setText(f"{Path(item.path).name} — {format_bytes(item.size_bytes)}")
            self.path.setText(item.path)
        for button in (*self.buttons.values(), self.open_button):
            button.setEnabled(item is not None)
