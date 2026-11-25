"""Optimizer page: pick a mode, review recommendations, apply reversibly."""

from __future__ import annotations

from typing import cast

from PySide6.QtCore import Qt, QThreadPool
from PySide6.QtWidgets import QHBoxLayout, QHeaderView, QTreeWidgetItem, QVBoxLayout, QWidget
from qfluentwidgets import (
    CheckBox,
    FluentIcon,
    IndeterminateProgressBar,
    MessageBox,
    PrimaryPushButton,
    PushButton,
    SegmentedWidget,
    TreeWidget,
)

from tidyai.actions import (
    ApplyReport,
    OptimizerService,
    OptimizerState,
    Recommendation,
    Recommendations,
)
from tidyai.ai import OptimizeMode
from tidyai.core.container import Services
from tidyai.core.events import TOPIC_NAVIGATE
from tidyai.core.i18n import tr
from tidyai.safety import ActionType
from tidyai.ui.theme import SPACE_M, SPACE_S
from tidyai.ui.widgets.cards import (
    Card,
    EmptyState,
    HeroCard,
    IconBadge,
    Label,
    Pill,
    clear_layout,
    translated,
)
from tidyai.ui.widgets.page import Page, align_headers
from tidyai.ui.widgets.payload_dialog import confirm_payload
from tidyai.ui.widgets.workers import Worker

MODES: tuple[OptimizeMode, ...] = ("performance", "balanced", "quality")
ACTION_ICONS = {
    ActionType.DISABLE_STARTUP_ENTRY: FluentIcon.POWER_BUTTON,
    ActionType.SET_POWER_PLAN: FluentIcon.SPEED_HIGH,
    ActionType.CLEAR_CATEGORY: FluentIcon.BROOM,
    ActionType.SUGGEST_MANUAL: FluentIcon.HELP,
}
IMPACT_TONES = {"high": "keep", "medium": "review", "low": "safe"}


def _title(item: Recommendation) -> str:
    kind = item.action.type
    if kind is ActionType.DISABLE_STARTUP_ENTRY:
        return tr("optimizer.action_disable", name=item.subject)
    if kind is ActionType.SET_POWER_PLAN:
        return tr("optimizer.action_power", name=tr(f"power.plan_{item.subject}"))
    if kind is ActionType.CLEAR_CATEGORY:
        return tr("optimizer.action_clean", name=tr(f"cleaner.category_{item.subject}"))
    return item.subject


class RecommendationCard(Card):
    def __init__(
        self, item: Recommendation, on_open: object, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent, padding=14, hoverable=True)
        self.item = item
        row = QHBoxLayout()
        row.setSpacing(12)
        self.checkbox: CheckBox | None = None
        if item.executable:
            self.checkbox = CheckBox()
            self.checkbox.setFixedWidth(28)
            self.checkbox.setAccessibleName(_title(item))
            row.addWidget(self.checkbox, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(
            IconBadge(ACTION_ICONS[item.action.type], size=36), 0, Qt.AlignmentFlag.AlignTop
        )
        texts = QVBoxLayout()
        texts.setSpacing(3)
        title = Label(role="strong", text=_title(item), wrap=True)
        title.setToolTip(item.detail)
        texts.addWidget(title)
        if item.action.reason:
            texts.addWidget(Label(role="caption", text=item.action.reason, wrap=True))
        row.addLayout(texts, 1)
        if not item.allowed:
            tag = Pill(tr("optimizer.blocked"), "keep")
            tag.setToolTip(item.blocked_reason)
            row.addWidget(tag, 0, Qt.AlignmentFlag.AlignVCenter)
        elif item.action.type is ActionType.SUGGEST_MANUAL:
            row.addWidget(Pill(tr("optimizer.manual_suggestion")), 0, Qt.AlignmentFlag.AlignVCenter)
        elif item.action.type is ActionType.CLEAR_CATEGORY:
            button = PushButton(tr("optimizer.open_cleaner"))
            button.clicked.connect(on_open)
            row.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)
        else:
            row.addWidget(
                Pill(tr("optimizer.reversible"), "safe"), 0, Qt.AlignmentFlag.AlignVCenter
            )
        self.content.addLayout(row)


class OptimizerPage(Page):
    def __init__(self, services: Services, parent: QWidget | None = None) -> None:
        super().__init__("optimizer.title", "optimizer.subtitle", max_width=1180, parent=parent)
        self.services = services
        self.service: OptimizerService = (
            cast(OptimizerService, services.optimizer)
            if services.optimizer is not None
            else self._default_service()
        )
        self.mode: OptimizeMode = "balanced"
        self._state: OptimizerState | None = None
        self._result: Recommendations | None = None
        self.cards: list[RecommendationCard] = []
        self._busy = False
        self._build_ui()

    def _default_service(self) -> OptimizerService:
        return OptimizerService(
            self.services.db,
            startup_loader=self.services.startup_entries,
            require_restore_point=self.services.config.safety.require_restore_point,
        )

    # -- UI ---------------------------------------------------------------
    def _build_ui(self) -> None:
        hero = HeroCard(padding=22)
        top = QHBoxLayout()
        top.setSpacing(SPACE_M)
        texts = QVBoxLayout()
        texts.setSpacing(SPACE_S)
        texts.addWidget(Label("optimizer.mode", "overline"))
        self.mode_switch = SegmentedWidget()
        for mode in MODES:
            self.mode_switch.addItem(
                routeKey=mode,
                text=tr(f"optimizer.{mode}"),
                onClick=lambda _=False, value=mode: self.set_mode(value),
            )
        self.mode_switch.setCurrentItem(self.mode)
        self.mode_switch.setMinimumWidth(380)
        texts.addWidget(self.mode_switch, 0, Qt.AlignmentFlag.AlignLeft)
        self.mode_hint = Label(role="muted", wrap=True)
        texts.addWidget(self.mode_hint)
        self.plan_label = Label(role="caption")
        texts.addWidget(self.plan_label)
        top.addLayout(texts, 1)
        self.analyze_button = translated(
            PrimaryPushButton(FluentIcon.ROBOT, ""), "optimizer.analyze"
        )
        self.analyze_button.setMinimumSize(220, 40)
        self.analyze_button.setMaximumWidth(260)
        self.analyze_button.clicked.connect(self.analyze)
        top.addWidget(self.analyze_button, 0, Qt.AlignmentFlag.AlignVCenter)
        hero.content.addLayout(top)
        self.progress = IndeterminateProgressBar(start=False)
        self.progress.setVisible(False)
        hero.content.addWidget(self.progress)
        self.body.addWidget(hero)

        header = QHBoxLayout()
        header.addWidget(Label("optimizer.recommendations", "heading"))
        header.addStretch(1)
        self.apply_button = translated(
            PrimaryPushButton(FluentIcon.ACCEPT, ""), "optimizer.apply_selected"
        )
        self.apply_button.setEnabled(False)
        self.apply_button.clicked.connect(self.apply_selected)
        header.addWidget(self.apply_button)
        self.body.addLayout(header)
        self.summary_label = Label(role="muted", wrap=True)
        self.body.addWidget(self.summary_label)
        self.empty = EmptyState(FluentIcon.SPEED_HIGH, "optimizer.empty_title", "optimizer.nothing")
        self.empty.setMinimumHeight(220)
        self.body.addWidget(self.empty)
        self._list = QVBoxLayout()
        self._list.setSpacing(SPACE_S)
        self.body.addLayout(self._list)
        self.body.addWidget(Label("optimizer.restore_point_note", "caption", wrap=True))

        table_card = Card(padding=16)
        table_card.content.addWidget(Label("optimizer.startup_entries", "heading"))
        self.startup_table = TreeWidget()
        self.startup_table.setRootIsDecorated(False)
        self.startup_table.setColumnCount(4)
        self.startup_table.setMinimumHeight(320)
        view = self.startup_table.header()
        view.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in (1, 2, 3):
            view.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        view.setStretchLastSection(False)
        table_card.content.addWidget(self.startup_table)
        self.body.addWidget(table_card)
        self.body.addStretch(1)
        self._refresh_texts()

    def _refresh_texts(self) -> None:
        self.mode_hint.setText(tr(f"optimizer.{self.mode}_desc"))
        for mode in MODES:
            self.mode_switch.widget(mode).setText(tr(f"optimizer.{mode}"))
        self.startup_table.setHeaderLabels(
            [
                tr("optimizer.col_name"),
                tr("optimizer.col_publisher"),
                tr("optimizer.col_scope"),
                tr("optimizer.col_impact"),
            ]
        )
        align_headers(self.startup_table)
        state = self._state
        active = state.active_plan if state else None
        name = tr("common.na")
        if active is not None:
            name = tr(f"power.plan_{active.key}") if active.key else active.name
        self.plan_label.setText(tr("optimizer.current_plan", name=name) if state else "")
        self._fill_startup()
        self._fill_recommendations()

    def set_mode(self, mode: OptimizeMode) -> None:
        if mode == self.mode:
            return
        self.mode = mode
        self.mode_switch.setCurrentItem(mode)
        self._result = None
        self._refresh_texts()

    def _fill_startup(self) -> None:
        self.startup_table.clear()
        for entry in self._state.entries if self._state else ():
            row = QTreeWidgetItem(
                [
                    entry.name,
                    entry.publisher,
                    tr(f"optimizer.scope_{entry.scope}"),
                    tr(f"optimizer.impact_{entry.impact}"),
                ]
            )
            row.setToolTip(0, entry.command)
            self.startup_table.addTopLevelItem(row)

    def _fill_recommendations(self) -> None:
        clear_layout(self._list)
        self.cards = []
        result = self._result
        items = result.items if result else ()
        for item in items:
            card = RecommendationCard(item, self._open_cleaner)
            if card.checkbox is not None:
                card.checkbox.toggled.connect(self._update_apply)
            self.cards.append(card)
            self._list.addWidget(card)
        self.empty.setVisible(not items)
        summary = ""
        if result is not None:
            online = result.used_ai and result.provider not in ("mock", "rules")
            source = tr("optimizer.source_ai" if online else "optimizer.source_rules")
            summary = f"{result.summary}  ({source})"
        self.summary_label.setText(summary)
        self.summary_label.setVisible(bool(summary))
        self._update_apply()

    def _selected(self) -> list[Recommendation]:
        return [
            card.item
            for card in self.cards
            if card.checkbox is not None and card.checkbox.isChecked()
        ]

    def _update_apply(self) -> None:
        self.apply_button.setEnabled(bool(self._selected()) and not self._busy)

    def _open_cleaner(self) -> None:
        self.services.bus.publish(TOPIC_NAVIGATE, "cleaner")

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.analyze_button.setEnabled(not busy)
        self.mode_switch.setEnabled(not busy)
        self.progress.setVisible(busy)
        if busy:
            self.progress.start()
        else:
            self.progress.stop()
        self._update_apply()

    # -- analysis ---------------------------------------------------------
    def analyze(self) -> None:
        if self._busy:
            return
        self._set_busy(True)
        service, mode, services = self.service, self.mode, self.services

        def gather() -> OptimizerState:
            try:
                snapshot = services.get_collector().collect_static()
            except Exception:
                snapshot = None
            return service.gather(mode, snapshot)

        self._start(gather, self._on_gathered)

    def _start(self, function: object, finished: object) -> None:
        worker = Worker(function)  # type: ignore[arg-type]
        worker.signals.finished.connect(finished)
        worker.signals.failed.connect(self._on_failed)
        QThreadPool.globalInstance().start(worker)

    def _on_gathered(self, payload: object) -> None:
        state = cast(OptimizerState, payload)
        self._state = state
        advisor = self.services.get_advisor()
        language = self.services.config.ui.language
        if self.services.config.llm.always_preview and not advisor.offline:
            prompt = advisor.preview_plan(state.context, language=language)
            if not confirm_payload(prompt, self.window()):
                self._set_busy(False)
                self._refresh_texts()
                return
        self._start(
            lambda: self.service.recommend(state, advisor, language=language),
            self._on_recommended,
        )

    def _on_recommended(self, payload: object) -> None:
        self._result = cast(Recommendations, payload)
        self._set_busy(False)
        self._refresh_texts()
        if self._result.error:
            self.info("warning", tr("errors.llm_failed"))

    def _on_failed(self, message: str) -> None:
        self._set_busy(False)
        self.info("error", message)

    # -- applying ---------------------------------------------------------
    def apply_selected(self) -> None:
        state, selected = self._state, self._selected()
        if self._busy or state is None or not selected:
            return
        listing = "\n".join(f"  • {_title(item)}" for item in selected)
        body = f"{listing}\n\n{tr('optimizer.reversible_note')}"
        box = MessageBox(tr("dialog.confirm_apply"), body, self.window())
        if not box.exec():
            return
        self._set_busy(True)

        def run() -> tuple[ApplyReport, OptimizerState]:
            self.services.capture_baseline()
            report = self.service.apply(state, selected)
            return report, self.service.gather(self.mode)

        self._start(run, self._on_applied)

    def _on_applied(self, payload: object) -> None:
        report, state = cast(tuple[ApplyReport, OptimizerState], payload)
        # Keep the hardware summary collected earlier; refresh entries and plans.
        self._state = state
        self._result = None
        self._set_busy(False)
        self._refresh_texts()
        if report.restore_point is not None and not report.restore_point.created:
            self.info("warning", tr("optimizer.restore_point_failed"))
        if report.applied:
            self.info("success", tr("optimizer.applied", count=len(report.applied)))
        for subject, reason in report.failed:
            self.info("error", f"{subject}: {reason}")

    def retranslate(self) -> None:
        super().retranslate()
        self._refresh_texts()
