"""Optimizer: diagnosis and AI plan, startup, Windows settings and processes."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, cast

from loguru import logger
from PySide6.QtCore import QThreadPool, QTimer
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    CheckBox,
    FluentIcon,
    IndeterminateProgressBar,
    LineEdit,
    MessageBox,
    PrimaryPushButton,
    PushButton,
    SegmentedWidget,
)

from tidyai.actions import (
    TWEAKS,
    ApplyReport,
    Finding,
    OptimizerService,
    OptimizerState,
    Recommendation,
    Recommendations,
    close_application,
    diagnose,
    is_protected,
)
from tidyai.actions.programs import program_facts
from tidyai.actions.startup import is_protected as is_protected_entry
from tidyai.ai import OptimizeMode
from tidyai.ai.plan import FileAnswer, build_explain_prompt
from tidyai.core.container import Services
from tidyai.core.events import TOPIC_NAVIGATE
from tidyai.core.i18n import tr
from tidyai.safety import UndoResult
from tidyai.system.models import SystemSnapshot
from tidyai.ui.theme import SPACE_M, SPACE_S
from tidyai.ui.widgets.cards import (
    Card,
    EmptyState,
    HeroCard,
    Label,
    clear_layout,
    translated,
)
from tidyai.ui.widgets.optimizer_rows import (
    ExplainableCard,
    FindingCard,
    ProcessRow,
    RecommendationCard,
    StartupRow,
    TweakRow,
    title_of,
)
from tidyai.ui.widgets.page import Page
from tidyai.ui.widgets.payload_dialog import confirm_payload
from tidyai.ui.widgets.workers import Worker

MODES: tuple[OptimizeMode, ...] = ("performance", "balanced", "quality")
SECTIONS = ("overview", "startup", "tweaks", "processes")
GOALS = ("games", "boot", "battery", "memory")
PROCESS_LIMIT = 20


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
        self.section = "overview"
        self._state: OptimizerState | None = None
        self._snapshot: SystemSnapshot | None = None
        self._result: Recommendations | None = None
        self._findings: list[Finding] = []
        self.cards: list[RecommendationCard] = []
        self.finding_cards: list[FindingCard] = []
        self.startup_rows: list[StartupRow] = []
        self.tweak_rows: list[TweakRow] = []
        self.process_rows: list[ProcessRow] = []
        self._busy = False
        self._grid_columns = 2
        self._build_ui()
        self._render()

    def _default_service(self) -> OptimizerService:
        return OptimizerService(
            self.services.db,
            startup_loader=self.services.startup_entries,
            process_loader=lambda: self.services.top_processes(PROCESS_LIMIT),
            require_restore_point=self.services.config.safety.require_restore_point,
        )

    # -- UI -------------------------------------------------------------------
    def _build_ui(self) -> None:
        self.refresh_button = translated(PushButton(FluentIcon.SYNC, ""), "common.refresh")
        self.refresh_button.setMinimumHeight(36)
        self.refresh_button.clicked.connect(self.refresh)
        self.add_header_action(self.refresh_button)

        tab_row = QHBoxLayout()
        self.tabs = SegmentedWidget()
        for name in SECTIONS:
            self.tabs.addItem(
                routeKey=name,
                text=tr(f"optimizer.tab_{name}"),
                onClick=lambda _=False, value=name: self.show_section(value),
            )
        self.tabs.setCurrentItem(self.section)
        tab_row.addWidget(self.tabs)
        tab_row.addStretch(1)
        self.body.addLayout(tab_row)
        self.progress = IndeterminateProgressBar(start=False)
        self.progress.setVisible(False)
        self.body.addWidget(self.progress)

        self.sections: dict[str, QWidget] = {}
        self._layouts: dict[str, QVBoxLayout] = {}
        for name in SECTIONS:
            holder = QWidget()
            holder.setObjectName("transparent")
            layout = QVBoxLayout(holder)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(SPACE_M)
            holder.setVisible(name == self.section)
            self.sections[name] = holder
            self._layouts[name] = layout
            self.body.addWidget(holder)
        self.body.addStretch(1)
        self._build_overview(self._layouts["overview"])
        self._startup_list = self._build_section("startup")
        self._tweak_list = self._build_section("tweaks")
        self._process_list = self._build_section("processes")

    def _build_section(self, name: str) -> QVBoxLayout:
        layout = self._layouts[name]
        layout.addWidget(Label(f"optimizer.{name}_hint", "muted", wrap=True))
        rows = QVBoxLayout()
        rows.setSpacing(SPACE_S)
        layout.addLayout(rows)
        return rows

    def _build_overview(self, layout: QVBoxLayout) -> None:
        hero = HeroCard(padding=22)
        hero.content.setSpacing(SPACE_S + 2)
        hero.content.addWidget(Label("optimizer.doctor", "heading"))
        hero.content.addWidget(Label("optimizer.doctor_hint", "muted", wrap=True))
        ask_row = QHBoxLayout()
        ask_row.setSpacing(SPACE_S)
        self.goal_input = LineEdit()
        self.goal_input.setMaxLength(200)
        self.goal_input.setMinimumHeight(40)
        self.goal_input.setPlaceholderText(tr("optimizer.goal_placeholder"))
        self.goal_input.returnPressed.connect(self.analyze)
        ask_row.addWidget(self.goal_input, 1)
        self.analyze_button = translated(
            PrimaryPushButton(FluentIcon.ROBOT, ""), "optimizer.analyze"
        )
        self.analyze_button.setMinimumSize(200, 40)
        self.analyze_button.clicked.connect(self.analyze)
        ask_row.addWidget(self.analyze_button)
        hero.content.addLayout(ask_row)
        chips = QHBoxLayout()
        chips.setSpacing(SPACE_S)
        self.goal_chips: list[PushButton] = []
        for goal in GOALS:
            chip = translated(PushButton(), f"optimizer.goal_{goal}")
            chip.clicked.connect(lambda _=False, value=goal: self.use_goal(value))
            chips.addWidget(chip)
            self.goal_chips.append(chip)
        chips.addStretch(1)
        hero.content.addLayout(chips)
        mode_row = QHBoxLayout()
        mode_row.setSpacing(SPACE_M)
        self.mode_switch = SegmentedWidget()
        for mode in MODES:
            self.mode_switch.addItem(
                routeKey=mode,
                text=tr(f"optimizer.{mode}"),
                onClick=lambda _=False, value=mode: self.set_mode(value),
            )
        self.mode_switch.setCurrentItem(self.mode)
        mode_row.addWidget(Label("optimizer.power_label", "strong"))
        mode_row.addWidget(self.mode_switch)
        hints = QVBoxLayout()
        hints.setSpacing(0)
        self.mode_hint = Label(role="caption", wrap=True)
        self.plan_label = Label(role="caption")
        hints.addWidget(self.mode_hint)
        hints.addWidget(self.plan_label)
        mode_row.addLayout(hints, 1)
        hero.content.addLayout(mode_row)
        layout.addWidget(hero)

        # The plan appears right under the question once there is one.
        self.plan_card = Card(padding=18)
        header = QHBoxLayout()
        header.addWidget(Label("optimizer.recommendations", "heading"))
        header.addStretch(1)
        self.select_all_button = translated(PushButton(), "optimizer.select_all")
        self.select_all_button.clicked.connect(self.toggle_all)
        header.addWidget(self.select_all_button)
        self.apply_button = translated(
            PrimaryPushButton(FluentIcon.ACCEPT, ""), "optimizer.apply_selected"
        )
        self.apply_button.clicked.connect(self.apply_selected)
        header.addWidget(self.apply_button)
        self.plan_card.content.addLayout(header)
        self.summary_label = Label(role="muted", wrap=True)
        self.plan_card.content.addWidget(self.summary_label)
        self._list = QVBoxLayout()
        self._list.setSpacing(SPACE_S)
        self.plan_card.content.addLayout(self._list)
        self.plan_card.content.addWidget(
            Label("optimizer.restore_point_note", "caption", wrap=True)
        )
        layout.addWidget(self.plan_card)

        layout.addWidget(Label("optimizer.diagnosis", "heading"))
        self.empty = EmptyState(
            FluentIcon.SPEED_HIGH, "optimizer.measuring", "optimizer.measuring_body"
        )
        self.empty.setMinimumHeight(200)
        layout.addWidget(self.empty)
        self._grid = QGridLayout()
        self._grid.setSpacing(SPACE_M)
        layout.addLayout(self._grid)

    # -- navigation -------------------------------------------------------------
    def show_section(self, name: str) -> None:
        self.section = name
        self.tabs.setCurrentItem(name)
        for key, widget in self.sections.items():
            widget.setVisible(key == name)

    def _open_target(self, target: str) -> None:
        if target in SECTIONS:
            self.show_section(target)
        else:
            self.services.bus.publish(TOPIC_NAVIGATE, target)

    def on_shown(self) -> None:
        if self._state is None and not self._busy:
            self.refresh()

    def showEvent(self, event: object) -> None:
        super().showEvent(event)  # type: ignore[arg-type]
        self.on_shown()

    def resizeEvent(self, event: object) -> None:
        super().resizeEvent(event)  # type: ignore[arg-type]
        columns = 1 if self.width() < 760 else 2
        if columns != self._grid_columns:
            self._grid_columns = columns
            self._fill_findings()

    # -- rendering ----------------------------------------------------------------
    def set_mode(self, mode: OptimizeMode) -> None:
        if mode == self.mode:
            return
        self.mode = mode
        self.mode_switch.setCurrentItem(mode)
        self._result = None
        self._diagnose()
        self._render()

    def use_goal(self, goal: str) -> None:
        self.goal_input.setText(tr(f"optimizer.goal_{goal}_text"))
        self.analyze()

    def _render(self) -> None:
        self.mode_hint.setText(tr(f"optimizer.{self.mode}_desc"))
        for mode in MODES:
            self.mode_switch.widget(mode).setText(tr(f"optimizer.{mode}"))
        for name in SECTIONS:
            self.tabs.widget(name).setText(tr(f"optimizer.tab_{name}"))
        active = self._state.active_plan if self._state else None
        name = tr("common.na")
        if active is not None:
            name = tr(f"power.plan_{active.key}") if active.key else active.name
        self.plan_label.setText(tr("optimizer.current_plan", name=name) if self._state else "")
        self._fill_findings()
        self._fill_recommendations()
        self._fill_startup()
        self._fill_tweaks()
        self._fill_processes()

    def _fill_findings(self) -> None:
        clear_layout(self._grid)
        self.finding_cards = []
        for index, finding in enumerate(self._findings):
            card = FindingCard(finding, self._open_target)
            self.finding_cards.append(card)
            self._grid.addWidget(card, index // self._grid_columns, index % self._grid_columns)
        for column in range(2):
            self._grid.setColumnStretch(column, 1 if column < self._grid_columns else 0)
        self.empty.setVisible(not self._findings)

    def _fill_recommendations(self) -> None:
        clear_layout(self._list)
        self.cards = []
        result = self._result
        self.plan_card.setVisible(result is not None)
        for item in result.items if result else ():
            card = RecommendationCard(
                item,
                lambda: self._open_target("cleaner"),
                language=self.services.config.ui.language,
                # Only a cloud model's own wording is shown next to a program.
                model_reason=result is not None
                and result.used_ai
                and result.provider not in ("mock", "rules", "ollama"),
            )
            if card.checkbox is not None:
                card.checkbox.toggled.connect(lambda _: self._update_apply())
            self.cards.append(card)
            self._list.addWidget(card)
        if result is not None:
            online = result.used_ai and result.provider not in ("mock", "rules")
            source = tr("optimizer.source_ai" if online else "optimizer.source_rules")
            self.summary_label.setText(f"{result.summary}  ({source})")
        self._update_apply()

    def _fill_startup(self) -> None:
        clear_layout(self._startup_list)
        self.startup_rows = []
        state = self._state
        if state is None:
            return
        for entry in state.entries:
            locked = ""
            if entry.scope != "user":
                locked = "optimizer.scope_machine"
            elif is_protected_entry(entry):
                locked = "optimizer.protected"
            self._add_startup(StartupRow(entry.name, entry=entry, locked_reason=locked))
        for action_id, name in self.service.disabled_startup():
            self._add_startup(StartupRow(name, action_id=action_id))

    def _add_startup(self, row: StartupRow) -> None:
        row.switch.checkedChanged.connect(
            lambda checked, item=row: self._toggle_startup(item, checked)
        )
        row.ask_button.clicked.connect(lambda _=False, item=row: self.explain_startup(item))
        self.startup_rows.append(row)
        self._startup_list.addWidget(row)

    def _fill_tweaks(self) -> None:
        clear_layout(self._tweak_list)
        self.tweak_rows = []
        state = self._state
        if state is None:
            return
        for tweak in TWEAKS:
            if tweak.id not in state.tweaks:
                continue
            row = TweakRow(tweak, state.tweaks[tweak.id], self.mode in tweak.modes)
            row.switch.checkedChanged.connect(
                lambda checked, item=row: self._toggle_tweak(item, checked)
            )
            self.tweak_rows.append(row)
            self._tweak_list.addWidget(row)

    def _fill_processes(self) -> None:
        clear_layout(self._process_list)
        self.process_rows = []
        processes = self._state.processes if self._state else ()
        largest = max((item.ram_mb for item in processes), default=1)
        for process in processes[:PROCESS_LIMIT]:
            row = ProcessRow(process, largest, is_protected(process.name))
            row.ask_button.clicked.connect(lambda _=False, item=row: self.explain_process(item))
            row.close_button.clicked.connect(lambda _=False, item=row: self.close_process(item))
            self.process_rows.append(row)
            self._process_list.addWidget(row)

    def _diagnose(self) -> None:
        state = self._state
        if state is None:
            self._findings = []
            return
        scan = next(
            (row for row in self.services.db.list_scans(limit=10) if row.status == "complete"),
            None,
        )
        junk = None if scan is None else max(0, scan.total_size_bytes - scan.freed_bytes)
        self._findings = diagnose(
            self._snapshot,
            startup=state.entries,
            processes=state.processes,
            tweak_states=state.tweaks,
            recommended=[tweak.id for tweak in TWEAKS if self.mode in tweak.modes],
            junk_bytes=junk,
        )

    # -- background work ----------------------------------------------------------
    def _selected(self) -> list[Recommendation]:
        return [
            card.item
            for card in self.cards
            if card.checkbox is not None and card.checkbox.isChecked()
        ]

    def _boxes(self) -> list[CheckBox]:
        return [
            card.checkbox
            for card in self.cards
            if card.checkbox is not None and card.checkbox.isEnabled()
        ]

    def toggle_all(self) -> None:
        """Tick everything that can be applied, or untick it all."""
        boxes = self._boxes()
        wanted = not all(box.isChecked() for box in boxes)
        for box in boxes:
            box.setChecked(wanted)

    def _update_apply(self) -> None:
        count = len(self._selected())
        self.apply_button.setEnabled(bool(count) and not self._busy)
        text = tr("optimizer.apply_selected")
        self.apply_button.setText(f"{text} ({count})" if count else text)
        boxes = self._boxes()
        self.select_all_button.setVisible(bool(boxes))
        every = bool(boxes) and all(box.isChecked() for box in boxes)
        self.select_all_button.setText(
            tr("optimizer.select_nothing" if every else "optimizer.select_all")
        )

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        for widget in (
            self.analyze_button,
            self.refresh_button,
            self.mode_switch,
            self.goal_input,
            *self.goal_chips,
            self.sections["startup"],
            self.sections["tweaks"],
        ):
            widget.setEnabled(not busy)
        self.progress.setVisible(busy)
        if busy:
            self.progress.start()
        else:
            self.progress.stop()
        self._update_apply()

    def _start(
        self,
        function: Callable[[], Any],
        finished: Callable[[object], None],
        failed: Callable[[str], None] | None = None,
    ) -> None:
        worker = Worker(function)
        worker.signals.finished.connect(finished)
        worker.signals.failed.connect(failed or self._on_failed)
        QThreadPool.globalInstance().start(worker)

    def _gather(
        self, reload: tuple[str, ...] | None = None
    ) -> tuple[OptimizerState, SystemSnapshot | None]:
        """Read everything, or just ``reload`` on top of what is already known."""
        collector = self.services.get_collector()
        try:
            snapshot = collector.refresh_live(collector.collect_static())
        except Exception:
            logger.exception("Hardware facts unavailable")
            snapshot = None
        goal = self.goal_input.text().strip()
        if reload is None or self._state is None:
            return self.service.gather(self.mode, snapshot, goal=goal), snapshot
        state = self.service.gather(
            self.mode, snapshot, goal=goal, previous=self._state, reload=reload
        )
        return state, snapshot

    def _store(self, payload: object) -> OptimizerState:
        state, snapshot = cast(tuple[OptimizerState, SystemSnapshot | None], payload)
        self._state, self._snapshot = state, snapshot
        self._diagnose()
        return state

    def refresh(self) -> None:
        if self._busy:
            return
        self._set_busy(True)
        self._start(self._gather, self._on_refreshed)

    def _on_refreshed(self, payload: object) -> None:
        self._store(payload)
        self._set_busy(False)
        self._render()

    def analyze(self) -> None:
        if self._busy:
            return
        self.show_section("overview")
        self._set_busy(True)
        self._start(self._gather, self._on_gathered)

    def _on_gathered(self, payload: object) -> None:
        state = self._store(payload)
        advisor = self.services.get_advisor()
        language = self.services.config.ui.language
        if self.services.config.llm.always_preview and not advisor.offline:
            prompt = advisor.preview_plan(state.context, language=language)
            if not confirm_payload(prompt, self.window(), self.services):
                self._set_busy(False)
                self._render()
                return
        self._start(
            lambda: self.service.recommend(state, advisor, language=language),
            self._on_recommended,
        )

    def _on_recommended(self, payload: object) -> None:
        self._result = cast(Recommendations, payload)
        self._set_busy(False)
        self._render()
        if self._result.error:
            self.info("warning", tr("errors.llm_failed"))

    def _on_failed(self, message: str) -> None:
        self._set_busy(False)
        self._render()
        self.info("error", message)

    # -- changes ----------------------------------------------------------------
    def apply_selected(self) -> None:
        state, selected = self._state, self._selected()
        if self._busy or state is None or not selected:
            return
        listing = "\n".join(f"  • {title_of(item)}" for item in selected)
        body = f"{listing}\n\n{tr('optimizer.reversible_note')}"
        if not MessageBox(tr("dialog.confirm_apply"), body, self.window()).exec():
            return
        self._set_busy(True)

        def run() -> tuple[ApplyReport, object]:
            self.services.capture_baseline()
            report = self.service.apply(state, selected)
            return report, self._gather(("startup", "power"))

        self._start(run, self._on_applied)

    def _on_applied(self, payload: object) -> None:
        report, gathered = cast(tuple[ApplyReport, object], payload)
        self._store(gathered)
        self._result = None
        self._set_busy(False)
        self._render()
        if report.restore_point is not None and not report.restore_point.created:
            self.info("warning", tr("optimizer.restore_point_failed"))
        if report.applied:
            self.info("success", tr("optimizer.applied", count=len(report.applied)))
        for subject, reason in report.failed:
            self.info("error", f"{subject}: {reason}")

    def _change(
        self, action: Callable[[], UndoResult], done: str, reload: tuple[str, ...] = ()
    ) -> None:
        """Run one switch change, then re-read the real state of the system."""
        if self._busy:
            return
        self._set_busy(True)

        def run() -> tuple[UndoResult, object]:
            self.services.capture_baseline()
            result = action()
            return result, self._gather(reload)

        def finished(payload: object) -> None:
            result, gathered = cast(tuple[UndoResult, object], payload)
            self._store(gathered)
            self._result = None
            self._set_busy(False)
            self._render()
            if result.ok:
                self.info("success", done)
            else:
                self.info("error", result.message)

        self._start(run, finished)

    def _toggle_tweak(self, row: TweakRow, enabled: bool) -> None:
        key = "optimizer.changed_relogin" if row.tweak.needs_relogin else "optimizer.changed"
        self._change(lambda: self.service.set_tweak(row.tweak.id, enabled), tr(key))

    def _toggle_startup(self, row: StartupRow, enabled: bool) -> None:
        state = self._state
        if state is None:
            return
        if enabled and row.action_id is not None:
            action_id = row.action_id
            self._change(
                lambda: self.service.undo(action_id), tr("optimizer.changed"), ("startup",)
            )
            return
        entry = row.entry
        if enabled or entry is None:
            return

        def disable() -> UndoResult:
            report = self.service.disable_startup(state, entry.id)
            if report.applied:
                return UndoResult.success()
            reason = report.failed[0][1] if report.failed else tr("optimizer.blocked")
            return UndoResult.failure(reason)

        self._change(disable, tr("optimizer.changed"), ("startup",))

    def close_process(self, row: ProcessRow) -> None:
        name = row.process.name
        box = MessageBox(
            tr("optimizer.close_title", name=name), tr("optimizer.close_body"), self.window()
        )
        if not box.exec():
            return
        closer = self.services.app_closer or close_application
        asked = closer(name)
        self.services.db.add_audit(
            "optimize", "close_application", name, "ok" if asked else "no_window"
        )
        if not asked:
            self.info("warning", tr("optimizer.close_none", name=name))
            return
        self.info("success", tr("optimizer.close_asked", name=name))
        # Give the application a moment to close before measuring again.
        QTimer.singleShot(2500, self, self.refresh)

    # -- explanations -------------------------------------------------------------
    def explain_startup(self, row: StartupRow) -> None:
        entry = row.entry
        facts = program_facts(
            row.name,
            kind="startup entry",
            language=self.services.config.ui.language,
            publisher="" if entry is None else entry.publisher,
            impact="" if entry is None else entry.impact,
        )
        self._explain(row, facts, tr("optimizer.q_startup"))

    def explain_process(self, row: ProcessRow) -> None:
        process = row.process
        facts = program_facts(
            process.name,
            kind="running program",
            language=self.services.config.ui.language,
            ram_mb=process.ram_mb,
            cpu_pct=process.cpu_pct,
        )
        self._explain(row, facts, tr("optimizer.q_process"))

    def _explain(self, row: ExplainableCard, facts: dict[str, Any], question: str) -> None:
        advisor = self.services.get_advisor()
        language = self.services.config.ui.language
        if self.services.config.llm.always_preview and not advisor.offline:
            prompt = build_explain_prompt(facts, question, language=language)
            if not confirm_payload(prompt, self.window(), self.services):
                return
        row.set_waiting(True)

        def finished(payload: object) -> None:
            try:
                row.show_answer(cast(FileAnswer, payload))
            except RuntimeError:  # the list was rebuilt while the model answered
                logger.debug("Explanation arrived for a removed row")

        self._start(
            lambda: advisor.explain(facts, question, language=language),
            finished,
            lambda message: self.info("error", message),
        )

    def refresh_action(self) -> None:
        self.refresh()

    def retranslate(self) -> None:
        super().retranslate()
        self.goal_input.setPlaceholderText(tr("optimizer.goal_placeholder"))
        self._render()
