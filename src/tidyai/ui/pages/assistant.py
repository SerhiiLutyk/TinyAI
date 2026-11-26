"""AI assistant: text-only advice built from the anonymised system summary."""

from __future__ import annotations

from typing import Any, cast

from PySide6.QtCore import Qt, QThreadPool, QTimer
from PySide6.QtWidgets import QFrame, QHBoxLayout, QScrollArea, QVBoxLayout, QWidget
from qfluentwidgets import (
    FlowLayout,
    FluentIcon,
    IndeterminateProgressBar,
    LineEdit,
    PrimaryPushButton,
    PushButton,
)

from tidyai.actions import assistant_context
from tidyai.ai import Answer
from tidyai.ai.plan import build_chat_prompt
from tidyai.core.container import Services
from tidyai.core.events import TOPIC_NAVIGATE
from tidyai.core.i18n import tr
from tidyai.ui.theme import SPACE_M, SPACE_S
from tidyai.ui.widgets.cards import Card, Label, clear_layout, translated
from tidyai.ui.widgets.page import Page
from tidyai.ui.widgets.payload_dialog import confirm_payload
from tidyai.ui.widgets.workers import Worker

QUICK_QUESTIONS = ("assistant.q_slow", "assistant.q_space", "assistant.q_startup")


class Bubble(QWidget):
    def __init__(self, text: str, *, mine: bool, note: str = "") -> None:
        super().__init__()
        self.text = text
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        card = Card(padding=14, name="bubbleUser" if mine else "bubbleAi")
        card.setMaximumWidth(640)
        card.content.addWidget(Label("assistant.you" if mine else "assistant.ai", "accent"))
        body = Label(role="body", text=text, wrap=True)
        body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        body.setMinimumWidth(min(560, max(220, len(text) * 7)))
        card.content.addWidget(body)
        if note:
            card.content.addWidget(Label(role="caption", text=note))
        if mine:
            row.addStretch(1)
            row.addWidget(card)
        else:
            row.addWidget(card)
            row.addStretch(1)


class AssistantPage(Page):
    def __init__(self, services: Services, parent: QWidget | None = None) -> None:
        super().__init__(
            "assistant.title",
            "assistant.subtitle",
            scroll=False,
            max_width=980,
            parent=parent,
        )
        self.services = services
        self._busy = False
        self.messages: list[Bubble] = []
        self._build_ui()
        self.clear_chat()

    def _build_ui(self) -> None:
        self.clear_button = translated(PushButton(FluentIcon.DELETE, ""), "assistant.clear")
        self.clear_button.clicked.connect(self.clear_chat)
        self.add_header_action(self.clear_button)

        self.scroll = QScrollArea()
        self.scroll.setObjectName("pageScroll")
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setWidgetResizable(True)
        self.scroll.viewport().setAutoFillBackground(False)
        holder = QWidget()
        holder.setObjectName("transparent")
        self._chat = QVBoxLayout(holder)
        self._chat.setContentsMargins(0, 0, SPACE_S, 0)
        self._chat.setSpacing(SPACE_M)
        self._chat.addStretch(1)
        self.scroll.setWidget(holder)
        holder.setAutoFillBackground(False)
        self.body.addWidget(self.scroll, 1)

        self.progress = IndeterminateProgressBar(start=False)
        self.progress.setVisible(False)
        self.body.addWidget(self.progress)

        chip_holder = QWidget()
        chip_holder.setObjectName("transparent")
        chips = FlowLayout(chip_holder)
        chips.setContentsMargins(0, 0, 0, 0)
        chips.setHorizontalSpacing(SPACE_S)
        chips.setVerticalSpacing(SPACE_S)
        self.chips: list[PushButton] = []
        for key in QUICK_QUESTIONS:
            chip = translated(PushButton(), key)
            chip.clicked.connect(lambda _=False, value=key: self.ask(tr(value)))
            chips.addWidget(chip)
            self.chips.append(chip)
        for page, key in (("cleaner", "nav.cleaner"), ("optimizer", "nav.optimizer")):
            link = translated(PushButton(FluentIcon.RIGHT_ARROW, ""), key)
            link.clicked.connect(
                lambda _=False, value=page: self.services.bus.publish(TOPIC_NAVIGATE, value)
            )
            chips.addWidget(link)
        self.body.addWidget(chip_holder)

        row = QHBoxLayout()
        row.setSpacing(SPACE_S)
        self.input = LineEdit()
        self.input.setMaxLength(600)
        self.input.setMinimumHeight(40)
        self.input.setPlaceholderText(tr("assistant.placeholder"))
        self.input.returnPressed.connect(self.send)
        self.input.textChanged.connect(self._update_send)
        row.addWidget(self.input, 1)
        self.send_button = translated(PrimaryPushButton(FluentIcon.SEND, ""), "assistant.send")
        self.send_button.setMinimumHeight(40)
        self.send_button.clicked.connect(self.send)
        row.addWidget(self.send_button)
        self.body.addLayout(row)
        self.body.addWidget(Label("assistant.disclaimer", "caption", wrap=True))
        self._update_send()

    def _append(self, bubble: Bubble) -> None:
        self.messages.append(bubble)
        self._chat.insertWidget(self._chat.count() - 1, bubble)
        QTimer.singleShot(
            30,
            self,
            lambda: self.scroll.verticalScrollBar().setValue(
                self.scroll.verticalScrollBar().maximum()
            ),
        )

    def clear_chat(self) -> None:
        if self._busy:
            return
        clear_layout(self._chat)
        self._chat.addStretch(1)
        self.messages = []
        self._append(Bubble(tr("assistant.welcome"), mine=False))

    def _update_send(self) -> None:
        self.send_button.setEnabled(bool(self.input.text().strip()) and not self._busy)

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.progress.setVisible(busy)
        if busy:
            self.progress.start()
        else:
            self.progress.stop()
        for widget in (*self.chips, self.clear_button):
            widget.setEnabled(not busy)
        self._update_send()

    def send(self) -> None:
        self.ask(self.input.text())

    def ask(self, question: str) -> None:
        question = question.strip()
        if not question or self._busy:
            return
        self.input.clear()
        self._append(Bubble(question, mine=True))
        self._set_busy(True)
        services = self.services

        def collect() -> dict[str, Any]:
            snapshot = None
            count = None
            processes: list[Any] = []
            try:
                snapshot = services.get_collector().collect_static()
                if services.config.privacy.send_startup_entries:
                    count = len(services.startup_entries(include_tasks=False, check_exists=False))
                if services.config.privacy.send_processes:
                    processes = services.top_processes(8)
            except Exception:
                snapshot = None
            return assistant_context(
                services.db, snapshot, startup_count=count, processes=processes
            )

        worker = Worker(collect)
        worker.signals.finished.connect(lambda context: self._on_context(question, context))
        worker.signals.failed.connect(self._on_failed)
        QThreadPool.globalInstance().start(worker)

    def _on_context(self, question: str, payload: object) -> None:
        context = cast(dict[str, Any], payload)
        advisor = self.services.get_advisor()
        language = self.services.config.ui.language
        if self.services.config.llm.always_preview and not advisor.offline:
            prompt = build_chat_prompt(question, context, language=language)
            if not confirm_payload(prompt, self.window(), self.services):
                self._set_busy(False)
                return
        worker = Worker(advisor.ask, question, context, language=language)
        worker.signals.finished.connect(self._on_answer)
        worker.signals.failed.connect(self._on_failed)
        QThreadPool.globalInstance().start(worker)

    def _on_answer(self, payload: object) -> None:
        answer = cast(Answer, payload)
        self._set_busy(False)
        note = ""
        if answer.error:
            note = tr("errors.llm_failed")
        elif answer.provider in ("mock", "rules"):
            note = tr("assistant.offline")
        # The reply is rendered as plain text; it cannot trigger anything.
        self._append(Bubble(answer.text, mine=False, note=note))

    def _on_failed(self, _message: str) -> None:
        self._set_busy(False)
        self._append(Bubble(tr("assistant.error"), mine=False))

    def retranslate(self) -> None:
        super().retranslate()
        self.input.setPlaceholderText(tr("assistant.placeholder"))
        if len(self.messages) == 1:
            self.clear_chat()
