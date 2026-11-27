"""Guidance on the dashboard: the one thing to do now and the first steps."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import FluentIcon, PrimaryPushButton, PushButton, TransparentPushButton

from tidyai.core.i18n import tr
from tidyai.core.utils import format_bytes
from tidyai.system.models import SystemSnapshot
from tidyai.ui.theme import SPACE_M, SPACE_S
from tidyai.ui.widgets.cards import Card, IconBadge, Label, translated

#: A drive with less than this share free is worth mentioning first.
LOW_SPACE = 0.15
#: …and less than this: 10 % of a large drive is still plenty.
LOW_SPACE_BYTES = 50 * 1024**3
MUCH_JUNK = 1024**3
MANY_STARTUP = 8

#: ``(text key, icon, page)`` of the first steps.
STEPS = (
    ("guide.step_clean", FluentIcon.BROOM, "cleaner"),
    ("guide.step_disk", FluentIcon.PIE_SINGLE, "analyzer"),
    ("guide.step_boot", FluentIcon.SPEED_HIGH, "optimizer"),
    ("guide.step_ai", FluentIcon.ROBOT, "settings"),
)


@dataclass(frozen=True)
class Advice:
    """``key`` has ``_title``, ``_body`` and, with a page, ``_button`` texts."""

    key: str
    page: str = ""
    values: tuple[tuple[str, str], ...] = ()

    def text(self, part: str) -> str:
        return tr(f"guide.{self.key}_{part}", **dict(self.values))


def main_advice(snapshot: SystemSnapshot | None, *, junk: int | None, startup_count: int) -> Advice:
    """The most useful next step, most urgent first."""
    disks = [disk for disk in snapshot.disks if disk.total_bytes] if snapshot else []
    if any(disk.smart == "failing" for disk in disks):
        return Advice("failing")
    if disks:
        full = min(disks, key=lambda disk: disk.free_bytes / disk.total_bytes)
        share = full.free_bytes / full.total_bytes
        if share < LOW_SPACE and full.free_bytes < LOW_SPACE_BYTES:
            values = (("drive", full.label), ("free", format_bytes(full.free_bytes)))
            return Advice("space", "analyzer", values)
    if junk is None:
        return Advice("first", "cleaner")
    if junk >= MUCH_JUNK:
        return Advice("junk", "cleaner", (("size", format_bytes(junk)),))
    if startup_count > MANY_STARTUP:
        return Advice("startup", "optimizer", (("count", str(startup_count)),))
    return Advice("fine")


class AdviceCard(Card):
    """One sentence about what matters now, with the button that does it."""

    chosen = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, padding=16)
        self.advice = Advice("first", "cleaner")
        row = QHBoxLayout()
        row.setSpacing(SPACE_M)
        row.addWidget(IconBadge(FluentIcon.INFO, size=40))
        texts = QVBoxLayout()
        texts.setSpacing(2)
        self.title = Label(role="heading", wrap=True)
        self.body = Label(role="muted", wrap=True)
        texts.addWidget(self.title)
        texts.addWidget(self.body)
        row.addLayout(texts, 1)
        self.button = PrimaryPushButton("")
        self.button.setMinimumHeight(38)
        self.button.clicked.connect(lambda: self.chosen.emit(self.advice.page))
        row.addWidget(self.button)
        self.content.addLayout(row)
        self.show_advice(self.advice)

    def show_advice(self, advice: Advice) -> None:
        self.advice = advice
        self.title.setText(advice.text("title"))
        self.body.setText(advice.text("body"))
        self.button.setVisible(bool(advice.page))
        if advice.page:
            self.button.setText(advice.text("button"))


class WelcomeCard(Card):
    """Shown until the user says they know their way around."""

    chosen = Signal(str)

    def __init__(self, on_dismiss: Callable[[], None], parent: QWidget | None = None) -> None:
        super().__init__(parent, padding=18)
        head = QHBoxLayout()
        head.addWidget(Label("guide.welcome_title", "heading"), 1)
        self.dismiss_button = translated(TransparentPushButton(""), "guide.dismiss")
        self.dismiss_button.clicked.connect(lambda: (self.hide(), on_dismiss()))
        head.addWidget(self.dismiss_button)
        self.content.addLayout(head)
        self.content.addWidget(Label("guide.welcome_body", "muted", wrap=True))
        row = QHBoxLayout()
        row.setSpacing(SPACE_S)
        self.buttons: dict[str, PushButton] = {}
        for key, icon, page in STEPS:
            button = translated(PushButton(icon, ""), key)
            button.setMinimumHeight(38)
            button.clicked.connect(lambda _=False, value=page: self.chosen.emit(value))
            row.addWidget(button, 1)
            self.buttons[page] = button
        self.content.addLayout(row)
