"""Cards used by the optimizer sections."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import CheckBox, FluentIcon, PushButton, SwitchButton

from tidyai.actions import Finding, Recommendation, Tweak
from tidyai.actions.programs import display_name, program_note
from tidyai.ai.plan import FileAnswer
from tidyai.core.i18n import tr
from tidyai.core.utils import format_bytes
from tidyai.safety import ActionType
from tidyai.system.processes import ProcessInfo
from tidyai.system.startup import StartupEntry
from tidyai.ui.theme import SPACE_S
from tidyai.ui.widgets.cards import Card, IconBadge, Label, Pill, RiskBadge
from tidyai.ui.widgets.charts import MiniBar

ACTION_ICONS = {
    ActionType.DISABLE_STARTUP_ENTRY: FluentIcon.POWER_BUTTON,
    ActionType.SET_POWER_PLAN: FluentIcon.SPEED_HIGH,
    ActionType.CLEAR_CATEGORY: FluentIcon.BROOM,
    ActionType.SUGGEST_MANUAL: FluentIcon.HELP,
    ActionType.APPLY_TWEAK: FluentIcon.SETTING,
}
SEVERITY_TONES = {"bad": "keep", "warn": "review", "ok": "safe"}
IMPACT_TONES = {"high": "keep", "medium": "review", "low": "safe"}
FINDING_ICONS = {
    "memory": FluentIcon.TILES,
    "disk": FluentIcon.SAVE,
    "smart": FluentIcon.HEART,
    "uptime": FluentIcon.STOP_WATCH,
    "startup": FluentIcon.POWER_BUTTON,
    "tweaks": FluentIcon.SETTING,
    "junk": FluentIcon.BROOM,
}


def title_of(item: Recommendation) -> str:
    kind = item.action.type
    if kind is ActionType.DISABLE_STARTUP_ENTRY:
        return tr("optimizer.action_disable", name=display_name(item.subject))
    if kind is ActionType.SET_POWER_PLAN:
        return tr("optimizer.action_power", name=tr(f"power.plan_{item.subject}"))
    if kind is ActionType.CLEAR_CATEGORY:
        return tr("optimizer.action_clean", name=tr(f"cleaner.category_{item.subject}"))
    if kind is ActionType.APPLY_TWEAK:
        return tr(f"tweak.{item.subject}_title")
    return item.subject


def _texts(title: str, detail: str) -> tuple[QVBoxLayout, Label]:
    column = QVBoxLayout()
    column.setSpacing(3)
    heading = Label(role="strong", text=title, wrap=True)
    column.addWidget(heading)
    if detail:
        column.addWidget(Label(role="caption", text=detail, wrap=True))
    return column, heading


class RecommendationCard(Card):
    def __init__(
        self,
        item: Recommendation,
        on_open: Callable[[], None],
        parent: QWidget | None = None,
        *,
        language: str = "uk",
        model_reason: bool = True,
    ) -> None:
        super().__init__(parent, padding=14, hoverable=True)
        self.item = item
        row = QHBoxLayout()
        row.setSpacing(12)
        self.checkbox: CheckBox | None = None
        if item.executable:
            self.checkbox = CheckBox()
            self.checkbox.setFixedWidth(28)
            self.checkbox.setAccessibleName(title_of(item))
            row.addWidget(self.checkbox, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(
            IconBadge(ACTION_ICONS[item.action.type], size=36), 0, Qt.AlignmentFlag.AlignTop
        )
        reason = item.action.reason
        if item.action.type is ActionType.DISABLE_STARTUP_ENTRY:
            # What the program is comes from the built-in notes; small models
            # sometimes describe a different entry from the one they point at.
            note = program_note(item.subject, language)[1]
            reason = f"{note}\n{tr('optimizer.ai_says')} {reason}" if model_reason else note
        if item.action.type is ActionType.APPLY_TWEAK:
            about = tr(f"tweak.{item.subject}_body")
            reason = f"{about} {reason}".strip()
        texts, heading = _texts(title_of(item), reason)
        heading.setToolTip(item.detail)
        row.addLayout(texts, 1)
        centre = Qt.AlignmentFlag.AlignVCenter
        if not item.allowed:
            applied = item.blocked_reason == "already_applied"
            tag = Pill(
                tr("optimizer.already" if applied else "optimizer.blocked"),
                "safe" if applied else "keep",
            )
            tag.setToolTip(item.blocked_reason)
            row.addWidget(tag, 0, centre)
        elif item.action.type is ActionType.SUGGEST_MANUAL:
            row.addWidget(Pill(tr("optimizer.manual_suggestion")), 0, centre)
        elif item.action.type is ActionType.CLEAR_CATEGORY:
            button = PushButton(tr("optimizer.open_cleaner"))
            button.clicked.connect(on_open)
            row.addWidget(button, 0, centre)
        else:
            row.addWidget(Pill(tr("optimizer.reversible"), "safe"), 0, centre)
        self.content.addLayout(row)


class FindingCard(Card):
    """One measured problem (or a reassurance) with a way to act on it."""

    def __init__(
        self, finding: Finding, on_open: Callable[[str], None], parent: QWidget | None = None
    ) -> None:
        super().__init__(parent, padding=16, hoverable=True)
        self.finding = finding
        row = QHBoxLayout()
        row.setSpacing(12)
        row.addWidget(
            IconBadge(FINDING_ICONS.get(finding.id, FluentIcon.INFO), size=36),
            0,
            Qt.AlignmentFlag.AlignTop,
        )
        texts, _ = _texts(
            tr(finding.title_key, **dict(finding.values)),
            tr(finding.detail_key, **dict(finding.values)),
        )
        row.addLayout(texts, 1)
        self.content.addLayout(row)
        self.content.addStretch(1)
        foot = QHBoxLayout()
        foot.addWidget(
            Pill(tr(f"diag.severity_{finding.severity}"), SEVERITY_TONES[finding.severity])
        )
        foot.addStretch(1)
        self.button: PushButton | None = None
        if finding.target and finding.severity != "ok":
            self.button = PushButton(tr(f"diag.open_{finding.target}"))
            self.button.clicked.connect(lambda: on_open(finding.target))
            foot.addWidget(self.button)
        self.content.addLayout(foot)


class ExplainableCard(Card):
    """A row with an "ask the AI" button and room for the answer."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, padding=14, hoverable=True)
        self.row = QHBoxLayout()
        self.row.setSpacing(12)
        self.content.addLayout(self.row)
        self.ask_button = PushButton(FluentIcon.ROBOT, tr("optimizer.ask"))
        self.answer_box = Card(padding=12, name="inset")
        head = QHBoxLayout()
        self.answer_badge = RiskBadge("review")
        head.addWidget(self.answer_badge)
        head.addStretch(1)
        self.answer_box.content.addLayout(head)
        self.answer_label = Label(role="muted", wrap=True)
        self.answer_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.answer_box.content.addWidget(self.answer_label)
        self.answer_box.setVisible(False)
        self.content.addWidget(self.answer_box)

    def set_waiting(self, waiting: bool) -> None:
        self.ask_button.setEnabled(not waiting)
        self.ask_button.setText(tr("assistant.thinking" if waiting else "optimizer.ask"))

    def show_answer(self, answer: FileAnswer) -> None:
        self.set_waiting(False)
        text = answer.text
        if answer.error:
            text = f"{text}\n({tr('errors.llm_failed')})"
        self.answer_badge.set_risk(answer.risk)
        self.answer_label.setText(text)
        self.answer_box.setVisible(True)


class StartupRow(ExplainableCard):
    """One startup program with its on/off switch."""

    def __init__(
        self,
        name: str,
        *,
        entry: StartupEntry | None = None,
        action_id: int | None = None,
        locked_reason: str = "",
    ) -> None:
        super().__init__()
        self.name = name
        self.entry = entry
        #: Set for entries switched off here: the change that can be undone.
        self.action_id = action_id
        self.row.addWidget(IconBadge(FluentIcon.APPLICATION, size=36), 0, Qt.AlignmentFlag.AlignTop)
        column = QVBoxLayout()
        column.setSpacing(4)
        title = Label(role="strong", text=display_name(name), wrap=True)
        if entry is not None:
            title.setToolTip(entry.command)
        column.addWidget(title)
        tags = QHBoxLayout()
        tags.setSpacing(SPACE_S)
        if entry is None:
            tags.addWidget(Pill(tr("optimizer.switched_off")))
        else:
            tags.addWidget(Pill(tr(f"optimizer.impact_{entry.impact}"), IMPACT_TONES[entry.impact]))
            if entry.publisher and entry.publisher != "Unknown":
                tags.addWidget(Label(role="caption", text=entry.publisher))
        if locked_reason:
            tags.addWidget(Pill(tr(locked_reason)))
        tags.addStretch(1)
        column.addLayout(tags)
        self.row.addLayout(column, 1)
        self.row.addWidget(self.ask_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.switch = SwitchButton()
        self.switch.setOnText(tr("common.enabled"))
        self.switch.setOffText(tr("common.disabled"))
        self.switch.setChecked(entry is not None)
        self.switch.label.setText(tr("common.enabled" if entry else "common.disabled"))
        self.switch.label.setMinimumWidth(80)
        self.switch.setEnabled(not locked_reason)
        self.row.addWidget(self.switch, 0, Qt.AlignmentFlag.AlignVCenter)


class TweakRow(Card):
    def __init__(self, tweak: Tweak, enabled: bool, recommended: bool) -> None:
        super().__init__(padding=16, hoverable=True)
        self.tweak = tweak
        row = QHBoxLayout()
        row.setSpacing(12)
        row.addWidget(IconBadge(FluentIcon.SETTING, size=36), 0, Qt.AlignmentFlag.AlignTop)
        column = QVBoxLayout()
        column.setSpacing(4)
        column.addWidget(Label(role="strong", text=tr(tweak.text_key("title")), wrap=True))
        column.addWidget(Label(role="caption", text=tr(tweak.text_key("body")), wrap=True))
        tags = QHBoxLayout()
        tags.setSpacing(SPACE_S)
        if recommended:
            tags.addWidget(Pill(tr("optimizer.recommended"), "accent"))
        if tweak.needs_relogin:
            tags.addWidget(Pill(tr("optimizer.needs_relogin")))
        tags.addStretch(1)
        column.addLayout(tags)
        row.addLayout(column, 1)
        self.switch = SwitchButton()
        self.switch.setOnText(tr("common.enabled"))
        self.switch.setOffText(tr("common.disabled"))
        self.switch.setChecked(enabled)
        self.switch.label.setText(tr("common.enabled" if enabled else "common.disabled"))
        self.switch.label.setMinimumWidth(80)
        row.addWidget(self.switch, 0, Qt.AlignmentFlag.AlignVCenter)
        self.content.addLayout(row)


class ProcessRow(ExplainableCard):
    def __init__(self, process: ProcessInfo, largest_mb: int, protected: bool) -> None:
        super().__init__()
        self.process = process
        column = QVBoxLayout()
        column.setSpacing(6)
        name = process.name
        if process.instances > 1:
            name = f"{name}  ×{process.instances}"
        column.addWidget(Label(role="strong", text=name))
        bar = MiniBar(height=6)
        bar.set_fraction(process.ram_mb / max(1, largest_mb))
        column.addWidget(bar)
        self.row.addLayout(column, 1)
        usage = Label(
            role="caption",
            text=f"{format_bytes(process.ram_mb * 1024 * 1024)}\n"
            f"{tr('optimizer.cpu', value=f'{process.cpu_pct:.0f}')}",
        )
        usage.setMinimumWidth(86)
        usage.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.row.addWidget(usage)
        self.row.addWidget(self.ask_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.close_button = PushButton(FluentIcon.CLOSE, tr("optimizer.close_app"))
        self.close_button.setEnabled(not protected)
        if protected:
            self.close_button.setText(tr("optimizer.system_process"))
        self.close_button.setMinimumWidth(120)
        self.row.addWidget(self.close_button, 0, Qt.AlignmentFlag.AlignVCenter)
