"""Cleaner page: scan → review → (AI) → dry run → confirm → clean."""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path
from typing import cast

from PySide6.QtCore import QPoint, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QScrollArea,
    QStackedWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    Action,
    CheckBox,
    FluentIcon,
    MessageBox,
    PrimaryPushButton,
    ProgressBar,
    PushButton,
    RoundMenu,
    TransparentPushButton,
    TreeWidget,
)

from tidyai.ai import Advice, Candidate
from tidyai.cleaner import (
    CleanCategory,
    CleanEnvironment,
    CleanerScanner,
    CleanerService,
    CleanGroup,
    CleanItem,
    CleanReport,
    ScanResult,
    build_categories,
)
from tidyai.core.container import Services
from tidyai.core.decisions import KeptPaths, path_key
from tidyai.core.events import CleanProgress, ScanProgress
from tidyai.core.i18n import tr
from tidyai.core.recyclebin import BIN_DISABLED, TOO_BIG, recycle_block_reason
from tidyai.core.utils import (
    format_bytes,
    format_count,
    open_in_explorer,
    open_recycle_bin,
    shorten_path,
    system_free_space,
)
from tidyai.safety import RiskLevel, merge_verdict
from tidyai.ui.theme import NEUTRAL, RISK_COLORS, RISK_ICONS, SPACE_M, SPACE_S
from tidyai.ui.widgets.admin import AdminButton
from tidyai.ui.widgets.cards import (
    AnimatedNumber,
    Card,
    EmptyState,
    HeroCard,
    IconBadge,
    Label,
    Pill,
    RiskBadge,
    translated,
)
from tidyai.ui.widgets.decision_menu import decision_menu
from tidyai.ui.widgets.dialogs import confirm_permanent
from tidyai.ui.widgets.page import Page, align_headers
from tidyai.ui.widgets.payload_dialog import confirm_payload
from tidyai.ui.widgets.workers import ProgressWorker, Worker

PREVIEW_LIMIT = 500
LARGE_BYTES = 5 * 1024**3
LARGE_ITEMS = 1000

CATEGORY_ICONS: dict[str, FluentIcon] = {
    "temp": FluentIcon.STOP_WATCH,
    "browser": FluentIcon.GLOBE,
    "app": FluentIcon.APPLICATION,
    "thumbnails": FluentIcon.PHOTO,
    "crash": FluentIcon.FEEDBACK,
    "wer": FluentIcon.FLAG,
    "prefetch": FluentIcon.SPEED_HIGH,
    "update": FluentIcon.UPDATE,
    "delivery": FluentIcon.SHARE,
    "large": FluentIcon.ZIP_FOLDER,
    "duplicates": FluentIcon.COPY,
    "empty_dirs": FluentIcon.FOLDER,
}


class CategoryCard(Card):
    """One selectable scan category with size, count and risk badge."""

    toggled = Signal(str, bool)
    #: The user wants to see the files of this category.
    show_files = Signal(str)

    def __init__(self, category: CleanCategory, parent: QWidget | None = None) -> None:
        super().__init__(parent, padding=14, hoverable=True)
        self.category = category
        self._group: CleanGroup | None = None
        self._interactive = True

        self.setMinimumHeight(128)
        row = QHBoxLayout()
        row.setSpacing(10)
        self.checkbox = CheckBox()
        self.checkbox.setFixedWidth(28)
        self.checkbox.setEnabled(False)
        self.checkbox.setAccessibleName(tr(category.title_key))
        self.checkbox.toggled.connect(self._on_toggled)
        row.addWidget(self.checkbox, 0, Qt.AlignmentFlag.AlignVCenter)
        icon = CATEGORY_ICONS.get(category.id, FluentIcon.FOLDER)
        row.addWidget(IconBadge(icon, size=36), 0, Qt.AlignmentFlag.AlignTop)

        texts = QVBoxLayout()
        texts.setSpacing(3)
        title_row = QHBoxLayout()
        title_row.setSpacing(SPACE_S)
        self.title_label = Label(category.title_key, "strong", wrap=True)
        title_row.addWidget(self.title_label, 1)
        self.size_label = Label(role="strong", text="—")
        title_row.addWidget(self.size_label, 0, Qt.AlignmentFlag.AlignTop)
        texts.addLayout(title_row)
        self.description_label = Label(category.description_key, "caption", wrap=True)
        texts.addWidget(self.description_label)
        texts.addStretch(1)
        meta_row = QHBoxLayout()
        meta_row.setSpacing(SPACE_S)
        self.risk_badge = RiskBadge(category.risk.value)
        meta_row.addWidget(self.risk_badge)
        if category.requires_admin:
            self.risk_badge.setToolTip(tr("cleaner.admin_note"))
            meta_row.addWidget(Pill("UAC"))
        meta_row.addStretch(1)
        self.files_button = translated(
            TransparentPushButton(FluentIcon.VIEW, ""), "cleaner.show_files"
        )
        self.files_button.setVisible(False)
        self.files_button.clicked.connect(lambda: self.show_files.emit(self.category.id))
        meta_row.addWidget(self.files_button)
        self.count_label = Label(role="caption")
        meta_row.addWidget(self.count_label)
        texts.addLayout(meta_row)
        row.addLayout(texts, 1)
        self.content.addLayout(row)

    def _on_toggled(self, checked: bool) -> None:
        self.set_selected(checked)
        self.toggled.emit(self.category.id, checked)

    def set_group(self, group: CleanGroup | None) -> None:
        self._group = group
        self.files_button.setVisible(bool(group and group.has_items))
        if group is None:
            self.size_label.setText("—")
            self.count_label.setText("")
            self.checkbox.setEnabled(False)
            return
        self.size_label.setText(format_bytes(group.total_bytes) if group.has_items else "—")
        if group.has_items:
            count = group.file_count or group.item_count
            self.count_label.setText(tr("common.files", count=format_count(count)))
        elif group.available:
            self.count_label.setText(tr("cleaner.nothing_here"))
        else:
            self.count_label.setText(tr("cleaner.not_available"))
        self.checkbox.setEnabled(group.has_items and self._interactive)

    def set_interactive(self, interactive: bool) -> None:
        self._interactive = interactive
        self.checkbox.setEnabled(bool(self._group and self._group.has_items) and interactive)

    def set_checked(self, checked: bool) -> None:
        self.checkbox.blockSignals(True)
        self.checkbox.setChecked(checked)
        self.checkbox.blockSignals(False)
        self.set_selected(checked)

    def retranslate(self) -> None:
        self.risk_badge.set_risk(self.category.risk.value)
        self.set_group(self._group)


class CleanerPage(Page):
    def __init__(self, services: Services, parent: QWidget | None = None) -> None:
        super().__init__("cleaner.title", "cleaner.subtitle", max_width=1560, parent=parent)
        self.services = services
        self._signature = self._config_signature()
        injected = services.cleaner
        self.service: CleanerService = (
            cast(CleanerService, injected) if injected is not None else self._default_service()
        )
        self._result: ScanResult | None = None
        self._groups: dict[str, CleanGroup] = {}
        self._selection: set[str] = set()
        self._excluded: set[str] = set()
        self._advice: Advice | None = None
        #: Item id to the user's own verdict, and to the local model's opinion.
        self._mine: dict[str, RiskLevel] = {}
        self._opinions: dict[str, tuple[RiskLevel, float]] = {}
        #: When set, the list below shows this category only.
        self._only: str | None = None
        self._advising = False
        self._busy = False
        self._last_permanent = False
        self._cancel = threading.Event()
        self.cards: dict[str, CategoryCard] = {}
        self._build_ui()
        self._populate_cards()
        self._refresh_plan()

    def _config_signature(self) -> str:
        config = self.services.config
        return config.safety.model_dump_json() + config.scan.model_dump_json()

    def _default_service(self) -> CleanerService:
        environment = CleanEnvironment.defaults()
        config = self.services.config
        categories = build_categories(
            environment,
            enabled=config.scan.enabled_categories or None,
            safety=config.safety,
        )
        scanner = CleanerScanner(
            environment,
            categories=categories,
            user_roots=tuple(Path(root) for root in config.safety.extra_allowlist_roots),
            max_items_per_category=config.scan.max_results_per_category,
            timeout_per_category_s=config.scan.timeout_per_category_s,
        )
        return CleanerService(
            self.services.db,
            scanner,
            allow_permanent=config.safety.permanent_delete,
            require_restore_point=config.safety.require_restore_point,
            recycle_guard=recycle_block_reason,
        )

    def on_shown(self) -> None:
        """Apply changed safety settings without restarting the application."""
        signature = self._config_signature()
        if self._busy or self.services.cleaner is not None or signature == self._signature:
            return
        self._signature = signature
        self.service = self._default_service()
        self._result = None
        self._groups = {}
        self._selection.clear()
        self._excluded.clear()
        self.permanent_check.setChecked(False)
        self.permanent_check.setVisible(self.services.config.safety.permanent_delete)
        self._populate_cards()
        self._refresh_plan()

    # -- UI construction ------------------------------------------------
    def _build_ui(self) -> None:
        self.scan_button = translated(PrimaryPushButton(FluentIcon.SEARCH, ""), "cleaner.scan")
        self.scan_button.setMinimumHeight(38)
        self.scan_button.setMinimumWidth(150)
        self.scan_button.clicked.connect(self.start_scan)
        self.admin = AdminButton(self.services)
        self.add_header_action(self.admin)
        self.add_header_action(self.scan_button)

        self.body.addWidget(self._build_plan_card())

        heading = QHBoxLayout()
        heading.setSpacing(SPACE_S)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(Label("cleaner.categories", "heading"))
        titles.addWidget(Label("cleaner.categories_hint", "caption", wrap=True))
        heading.addLayout(titles, 1)
        self.select_safe_button = translated(PushButton(), "cleaner.select_all")
        self.select_safe_button.clicked.connect(self.select_safe)
        self.select_none_button = translated(PushButton(), "cleaner.select_none")
        self.select_none_button.clicked.connect(self.select_none)
        heading.addWidget(self.select_safe_button, 0, Qt.AlignmentFlag.AlignBottom)
        heading.addWidget(self.select_none_button, 0, Qt.AlignmentFlag.AlignBottom)
        self.body.addLayout(heading)
        self._cards_layout = QGridLayout()
        self._cards_layout.setSpacing(12)
        self.body.addLayout(self._cards_layout)
        self.review_card = self._build_review_card()
        self.body.addWidget(self.review_card, 1)

    def _relayout_cards(self) -> None:
        columns = 3 if self.width() >= 1180 else 2
        while self._cards_layout.count():
            self._cards_layout.takeAt(0)
        for index, card in enumerate(self.cards.values()):
            self._cards_layout.addWidget(card, index // columns, index % columns)
        for column in range(3):
            self._cards_layout.setColumnStretch(column, 1 if column < columns else 0)

    def resizeEvent(self, event: object) -> None:
        super().resizeEvent(event)  # type: ignore[arg-type]
        self._relayout_cards()

    def _build_plan_card(self) -> Card:
        card = HeroCard(padding=22)
        row = QHBoxLayout()
        row.setSpacing(28)

        summary = QVBoxLayout()
        summary.setSpacing(0)
        summary.addWidget(Label("cleaner.plan_title", "overline"))
        self.selected_size = AnimatedNumber(format_bytes)
        summary.addWidget(self.selected_size)
        self.selected_caption = Label(role="caption")
        summary.addWidget(self.selected_caption)
        row.addLayout(summary, 0)

        middle = QVBoxLayout()
        middle.setSpacing(6)
        middle.addStretch(1)
        self.found_label = Label(role="strong", wrap=True)
        middle.addWidget(self.found_label)
        self.status_label = Label(role="muted", wrap=True)
        middle.addWidget(self.status_label)
        self.progress = ProgressBar()
        self.progress.setVisible(False)
        middle.addWidget(self.progress)
        options = QHBoxLayout()
        options.setSpacing(SPACE_M)
        self.dry_check = translated(CheckBox(), "cleaner.dry_run")
        self.permanent_check = translated(CheckBox(), "cleaner.permanent")
        self.permanent_check.setVisible(self.services.config.safety.permanent_delete)
        options.addWidget(self.dry_check)
        options.addWidget(self.permanent_check)
        options.addStretch(1)
        middle.addLayout(options)
        middle.addStretch(1)
        row.addLayout(middle, 1)

        actions = QVBoxLayout()
        actions.setSpacing(SPACE_S)
        actions.addStretch(1)
        self.clean_button = translated(PrimaryPushButton(FluentIcon.BROOM, ""), "cleaner.clean_now")
        self.clean_button.setMinimumSize(210, 40)
        self.clean_button.clicked.connect(self.clean_now)
        actions.addWidget(self.clean_button)
        self.ai_button = translated(PushButton(FluentIcon.ROBOT, ""), "cleaner.ai_analyze")
        self.ai_button.setMinimumHeight(36)
        self.ai_button.setToolTip(tr("ai.advice_only"))
        self.ai_button.clicked.connect(self.analyze_with_ai)
        actions.addWidget(self.ai_button)
        self.cancel_button = translated(PushButton(FluentIcon.CLOSE, ""), "cleaner.cancel")
        self.cancel_button.setVisible(False)
        self.cancel_button.clicked.connect(self.cancel_operation)
        actions.addWidget(self.cancel_button)
        self.bin_button = translated(PushButton(FluentIcon.DELETE, ""), "history.open_bin")
        self.bin_button.setVisible(False)
        self.bin_button.clicked.connect(open_recycle_bin)
        actions.addWidget(self.bin_button)
        actions.addStretch(1)
        row.addLayout(actions, 0)
        card.content.addLayout(row)
        return card

    def _build_review_card(self) -> Card:
        card = Card(padding=16)
        card.setMinimumHeight(480)
        header = QHBoxLayout()
        header.addWidget(Label("cleaner.review_title", "heading"))
        header.addStretch(1)
        self.preview_note = Label(role="caption")
        header.addWidget(self.preview_note)
        self.all_button = translated(PushButton(FluentIcon.CANCEL, ""), "cleaner.show_all")
        self.all_button.setVisible(False)
        self.all_button.clicked.connect(lambda: self.show_category(None))
        header.addWidget(self.all_button)
        self.explorer_button = translated(
            PushButton(FluentIcon.FOLDER, ""), "common.open_in_explorer"
        )
        self.explorer_button.setEnabled(False)
        self.explorer_button.clicked.connect(self.open_selected)
        header.addWidget(self.explorer_button)
        card.content.addLayout(header)
        card.content.addWidget(Label("cleaner.review_hint", "caption", wrap=True))

        self.preview = TreeWidget()
        self.preview.setColumnCount(4)
        self.preview.setRootIsDecorated(False)
        self.preview.setUniformRowHeights(True)
        header_view = self.preview.header()
        header_view.setStretchLastSection(False)
        header_view.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        header_view.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        header_view.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        header_view.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.preview.setColumnWidth(0, 320)
        self.preview.setColumnWidth(1, 110)
        self.preview.setColumnWidth(2, 140)
        self._set_headers()
        self.preview.itemChanged.connect(self._on_item_changed)
        self.preview.itemSelectionChanged.connect(
            lambda: self.explorer_button.setEnabled(bool(self.preview.selectedItems()))
        )
        self.preview.itemDoubleClicked.connect(lambda *_: self.open_selected())
        self.preview.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.preview.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.preview.customContextMenuRequested.connect(self._show_preview_menu)

        self.stack = QStackedWidget()
        self.stack.addWidget(
            EmptyState(FluentIcon.SEARCH, "cleaner.empty_title", "cleaner.empty_body")
        )
        self.stack.addWidget(self.preview)
        card.content.addWidget(self.stack, 1)
        return card

    def _set_headers(self) -> None:
        self.preview.setHeaderLabels(
            [
                tr("cleaner.path"),
                tr("cleaner.col_size"),
                tr("cleaner.col_risk"),
                tr("cleaner.col_reason"),
            ]
        )
        align_headers(self.preview)

    def _populate_cards(self) -> None:
        for card in self.cards.values():
            card.hide()
            card.deleteLater()
        self.cards = {}
        for category in self.service.scanner.categories:
            card = CategoryCard(category)
            card.toggled.connect(self._on_category_toggled)
            card.show_files.connect(self.show_category)
            self.cards[category.id] = card
        self._relayout_cards()

    # -- scanning -------------------------------------------------------
    def start_scan(self) -> None:
        if self._busy:
            return
        self._cancel = threading.Event()
        self._set_busy(True)
        self.cancel_button.setText(tr("cleaner.cancel"))
        self.status_label.setText(tr("cleaner.scanning_note"))
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self._run(
            ProgressWorker(self.service.scan, cancel=self._cancel),
            self._on_scan_progress,
            self._on_scan_finished,
            self._on_scan_failed,
        )

    def _run(
        self,
        worker: ProgressWorker,
        progress: Callable[[object], None],
        finished: Callable[[object], None],
        failed: Callable[[str], None],
    ) -> None:
        worker.signals.progress.connect(progress)
        worker.signals.finished.connect(finished)
        worker.signals.failed.connect(failed)
        QThreadPool.globalInstance().start(worker)

    def _on_scan_progress(self, payload: object) -> None:
        if not isinstance(payload, ScanProgress):
            return
        if payload.total > 0:
            self.progress.setRange(0, payload.total)
            self.progress.setValue(payload.done)
        if payload.category:
            self.status_label.setText(tr("cleaner.scan_running", category=tr(payload.category)))

    def _on_scan_finished(self, result: object) -> None:
        self._set_busy(False)
        if not isinstance(result, ScanResult):
            self._on_scan_failed("invalid scan result")
            return
        self._result = result
        self._advice = None
        self._only = None
        self.bin_button.setVisible(False)
        self._excluded.clear()
        self._groups = {group.category_id: group for group in result.groups}
        self._selection = {
            group.category_id for group in result.groups if group.default_on and group.has_items
        }
        for category_id, card in self.cards.items():
            card.set_group(self._groups.get(category_id))
        self._read_opinions()
        self._excluded = self._cautious()
        self._sync_checks()
        self._refresh_plan()
        if result.cancelled:
            self.status_label.setText(tr("cleaner.scan_cancelled"))
            self.info("warning", tr("cleaner.scan_cancelled"))
            return
        self.status_label.setText(
            tr(
                "cleaner.scan_summary",
                size=format_bytes(result.total_bytes),
                count=result.category_count,
            )
        )
        self.info(
            "success",
            tr(
                "cleaner.scan_finished",
                count=format_count(result.item_count),
                size=format_bytes(result.total_bytes),
            ),
        )

    def _on_scan_failed(self, message: str) -> None:
        self._set_busy(False)
        self.status_label.setText("")
        self.info("error", tr("cleaner.scan_failed", message=message))

    # -- cleaning -------------------------------------------------------
    def clean_now(self) -> None:
        if self._busy or self._result is None:
            return
        items = self._selected_items()
        if not items:
            self.info("warning", tr("cleaner.selected_none"))
            return
        dry_run = self.dry_check.isChecked()
        permanent = (
            self.services.config.safety.permanent_delete or self.service.allow_permanent
        ) and self.permanent_check.isChecked()
        if not dry_run and not self._confirm(items, permanent=permanent):
            return
        self._start_clean(items, dry_run=dry_run, permanent=permanent)

    def _confirm(self, items: tuple[CleanItem, ...], *, permanent: bool) -> bool:
        total = sum(item.size_bytes for item in items)
        largest = sorted(items, key=lambda item: item.size_bytes, reverse=True)[:5]
        lines = [
            tr("cleaner.confirm_intro_permanent" if permanent else "cleaner.confirm_intro"),
            tr(
                "cleaner.confirm_counts",
                count=format_count(len(items)),
                size=format_bytes(total),
            ),
            "",
            tr("cleaner.confirm_top"),
            *[
                f"  • {shorten_path(item.path, parts=3)}  ({format_bytes(item.size_bytes)})"
                for item in largest
            ],
            "",
            tr("cleaner.permanent_warning" if permanent else "cleaner.confirm_note"),
        ]
        box = MessageBox(tr("cleaner.confirm_title"), "\n".join(lines), self.window())
        if not box.exec():
            return False
        if total >= LARGE_BYTES or len(items) >= LARGE_ITEMS:
            body = tr("dialog.large_body", size=format_bytes(total), count=len(items))
            if not MessageBox(tr("dialog.large_title"), body, self.window()).exec():
                return False
        return not permanent or confirm_permanent(self.window())

    def _start_clean(self, items: tuple[CleanItem, ...], *, dry_run: bool, permanent: bool) -> None:
        result = self._result
        if result is None:
            return
        self._last_permanent = permanent
        self._cancel = threading.Event()
        self._set_busy(True)
        self.cancel_button.setText(tr("cleaner.cancel_clean"))
        self.status_label.setText(tr("cleaner.cleaning"))
        self.progress.setValue(0)
        categories = sorted(self._selection)
        ids = {item.id for item in items}
        service, services, cancel = self.service, self.services, self._cancel

        def run(progress: Callable[[CleanProgress], None]) -> CleanReport:
            if not dry_run:
                services.capture_baseline()
            return service.clean(
                result,
                categories,
                dry_run=dry_run,
                permanent=permanent,
                progress=progress,
                cancel=cancel,
                item_ids=ids,
            )

        self._run(
            ProgressWorker(run),
            self._on_clean_progress,
            self._on_clean_finished,
            self._on_clean_failed,
        )

    def _on_clean_progress(self, payload: object) -> None:
        if not isinstance(payload, CleanProgress):
            return
        if payload.total > 0:
            self.progress.setRange(0, payload.total)
            self.progress.setValue(payload.done)
        if payload.current:
            self.status_label.setText(f"{tr('cleaner.cleaning')}  {Path(payload.current).name}")

    def _on_clean_finished(self, report: object) -> None:
        self._set_busy(False)
        if not isinstance(report, CleanReport):
            self._on_clean_failed("invalid clean result")
            return
        if self._result is not None and report.removed_ids:
            self._result = self._result.without_items(set(report.removed_ids))
            self._groups = {group.category_id: group for group in self._result.groups}
            for category_id, card in self.cards.items():
                card.set_group(self._groups.get(category_id))
            self._selection = {
                category_id
                for category_id in self._selection
                if (group := self._groups.get(category_id)) is not None and group.has_items
            }
            self._sync_checks()
        self._refresh_plan()

        counts = {
            "count": format_count(report.deleted),
            "size": format_bytes(report.freed_bytes),
        }
        if report.dry_run:
            message = tr("cleaner.dry_run_done", **counts)
            self.status_label.setText(message)
            self.info("info", message, title=tr("cleaner.dry_run_title"))
        elif report.cancelled:
            self.status_label.setText(tr("cleaner.cancelled"))
            self.info("warning", tr("cleaner.cancelled"))
        else:
            self.status_label.setText(
                tr("cleaner.cleaned_summary", **counts) if report.deleted else ""
            )
            if report.deleted:
                key = "cleaner.result_perm" if self._last_permanent else "cleaner.result_body"
                if self._last_permanent:
                    counts["space"] = system_free_space()
                self.info("success", tr(key, **counts), title=tr("cleaner.result_title"))
                self.status_label.setText(tr(key, **counts))
                self.bin_button.setVisible(not self._last_permanent)
                # The hero number becomes an animated "freed" counter.
                self.selected_size.set_value(0, animated=False)
                self.selected_size.set_value(report.freed_bytes)
                done = "cleaner.freed" if self._last_permanent else "cleaner.moved"
                self.selected_caption.setText(tr(done, size=counts["size"]))
        if report.restore_point is not None and not report.restore_point.created:
            self.info("warning", tr("cleaner.restore_point_failed"))
        if any(error.startswith((TOO_BIG, BIN_DISABLED)) for error in report.errors):
            self.info("warning", tr("cleaner.recycle_limit"))
        if report.skipped:
            self.info("warning", tr("cleaner.skipped", count=format_count(report.skipped)))

    def _on_clean_failed(self, message: str) -> None:
        self._set_busy(False)
        self.status_label.setText("")
        self.info("error", tr("cleaner.clean_failed", message=message))

    def cancel_operation(self) -> None:
        self._cancel.set()
        self.status_label.setText(tr("cleaner.cancelled"))

    # -- AI review ------------------------------------------------------
    def _candidates(self) -> tuple[Candidate, ...]:
        candidates: list[Candidate] = []
        items = sorted(self._selected_items(), key=lambda item: item.size_bytes, reverse=True)
        for item in items:
            try:
                candidates.append(
                    Candidate(
                        id=item.id,
                        label=(item.path.name or str(item.path))[:120],
                        folder=shorten_path(item.path.parent, parts=3)[:160],
                        size_bytes=item.size_bytes,
                        file_count=item.file_count,
                        rule_risk=self._rule_risk(item),
                        kind="junk",
                    )
                )
            except ValueError:  # pragma: no cover - defensive against odd names
                continue
        return tuple(candidates)

    def _rule_risk(self, item: CleanItem) -> RiskLevel:
        group = self._groups.get(item.category_id)
        return group.risk if group is not None else RiskLevel.REVIEW

    def analyze_with_ai(self) -> None:
        if self._busy or self._advising or self._result is None:
            return
        candidates = self._candidates()
        if not candidates:
            self.info("warning", tr("cleaner.selected_none"))
            return
        advisor = self.services.get_advisor()
        language = self.services.config.ui.language
        if self.services.config.llm.always_preview and not advisor.offline:
            prompt = advisor.preview(candidates, language=language, task="junk")
            if prompt is None:
                self.info("warning", tr("cleaner.ai_privacy"))
                return
            if not confirm_payload(prompt, self.window(), self.services):
                return
        self._advising = True
        self.ai_button.setEnabled(False)
        self.ai_button.setText(tr("cleaner.ai_analyzing"))
        self.status_label.setText(tr("cleaner.ai_analyzing"))
        worker = Worker(advisor.analyze, candidates, language=language, task="junk")
        worker.signals.finished.connect(self._on_advice_finished)
        worker.signals.failed.connect(self._on_advice_failed)
        QThreadPool.globalInstance().start(worker)

    def _on_advice_finished(self, advice: object) -> None:
        self._advising = False
        self.ai_button.setText(tr("cleaner.ai_analyze"))
        if not isinstance(advice, Advice):
            self._on_advice_failed("invalid advice result")
            return
        if not advice.used:
            self._advice = None
            self._refresh_plan()
            self.status_label.setText(tr("cleaner.ai_failed"))
            self.info("warning", tr("cleaner.ai_failed"))
            return
        self._advice = advice
        doubted = self._cautious()
        self._excluded |= doubted
        if self._result is not None and self._result.scan_id:
            self.services.db.update_item_verdicts(
                self._result.scan_id,
                {
                    item_id: (
                        verdict.ai_risk.value if verdict.ai_risk else None,
                        verdict.final_risk.value,
                        verdict.reason,
                    )
                    for item_id, verdict in advice.verdicts.items()
                },
            )
        self._refresh_plan()
        done = tr("cleaner.ai_done", count=len(advice.verdicts))
        self.status_label.setText(advice.summary or done)
        self.info("success", done)
        unticked = len(doubted & {item.id for item in self._listed_items()})
        if unticked:
            self.info("warning", tr("cleaner.ai_unticked", count=format_count(unticked)))

    def _on_advice_failed(self, message: str) -> None:
        self._advising = False
        self.ai_button.setText(tr("cleaner.ai_analyze"))
        self._advice = None
        self._refresh_plan()
        self.info("warning", f"{tr('cleaner.ai_failed')} {message}")

    # -- selection ------------------------------------------------------
    def show_category(self, category_id: str | None) -> None:
        """List the files of one category and bring the list into view."""
        self._only = category_id
        self._refresh_plan()
        if category_id is None:
            return
        area = self.findChild(QScrollArea)
        if area is not None:
            # The position is known only after the list has been laid out.
            QTimer.singleShot(
                0, self, lambda: area.verticalScrollBar().setValue(self.review_card.y())
            )

    def _cautious(self) -> set[str]:
        """Items left unticked until the user ticks them: doubted or kept.

        "Keep" always; "review" inside a category the rules call safe.  A category
        that needs review anyway was ticked by the user knowing that.
        """
        advice, result = self._advice, self._result
        if result is None:
            return set()
        safe = {key for key, group in self._groups.items() if group.risk is RiskLevel.SAFE}
        found = self._kept_ids()
        for item in result.items_for(set(self._groups)):
            doubts = []
            if advice is not None and (verdict := advice.verdicts.get(item.id)) is not None:
                doubts.append(verdict.final_risk)
            if item.id in self._opinions:
                doubts.append(self._opinions[item.id][0])
            if item.id in self._mine:
                doubts.append(self._mine[item.id])
            if RiskLevel.KEEP in doubts or (
                RiskLevel.REVIEW in doubts and item.category_id in safe
            ):
                found.add(item.id)
        return found

    def _kept_ids(self) -> set[str]:
        return {key for key, verdict in self._mine.items() if verdict is RiskLevel.KEEP}

    def _read_opinions(self) -> None:
        """Match the found items with the user's decisions and the local model."""
        self._mine, self._opinions = {}, {}
        if self._result is None:
            return
        decisions = self.services.db.list_decisions()
        kept = KeptPaths(d.path for d in decisions if d.verdict == "keep")
        exact = {path_key(d.path): RiskLevel(d.verdict) for d in decisions}
        for item in self._result.items_for(set(self._groups)):
            if kept.protects(item.path):
                self._mine[item.id] = RiskLevel.KEEP
            elif (mine := exact.get(path_key(item.path))) is not None:
                self._mine[item.id] = mine
            opinion = self.services.model_opinion(item.path, item.size_bytes)
            if opinion is not None:
                self._opinions[item.id] = opinion

    def decide(self, item_ids: list[str], verdict: str | None) -> None:
        """Store (or forget) the user's verdict about listed items."""
        if self._result is None:
            return
        chosen = set(item_ids)
        for item in self._result.items_for(set(self._groups)):
            if item.id not in chosen:
                continue
            if verdict is None:
                self.services.db.remove_decision(str(item.path))
            else:
                self.services.db.set_decision(
                    str(item.path),
                    verdict,
                    size_bytes=item.size_bytes,
                    rule_risk=self._rule_risk(item).value,
                )
        self._read_opinions()
        # An answer that allows deleting ticks nothing by itself.
        self._excluded |= chosen & self._cautious()
        self._refresh_plan()
        self.info("success", tr("decision.saved" if verdict else "decision.forgotten"))

    def _show_preview_menu(self, point: QPoint) -> None:
        row = self.preview.itemAt(point)
        if row is None or self._busy:
            return
        if not row.isSelected():
            self.preview.setCurrentItem(row)
        ids = [r.data(0, Qt.ItemDataRole.UserRole) for r in self.preview.selectedItems()]
        menu = RoundMenu(parent=self)
        menu.addAction(
            Action(
                FluentIcon.FOLDER,
                tr("common.open_in_explorer"),
                triggered=self.open_selected,
            )
        )
        menu.addMenu(decision_menu(menu, lambda verdict: self.decide(ids, verdict)))
        menu.exec(self.preview.viewport().mapToGlobal(point))

    def select_safe(self) -> None:
        self._selection = {
            category_id
            for category_id, group in self._groups.items()
            if group.risk is RiskLevel.SAFE and group.has_items
        }
        self._excluded = self._cautious()
        self._sync_checks()
        self._refresh_plan()

    def select_none(self) -> None:
        self._selection.clear()
        self._sync_checks()
        self._refresh_plan()

    def _sync_checks(self) -> None:
        for category_id, card in self.cards.items():
            card.set_checked(category_id in self._selection)

    def _on_category_toggled(self, category_id: str, checked: bool) -> None:
        if checked:
            self._selection.add(category_id)
            group = self._groups.get(category_id)
            if group is not None:
                self._excluded -= {item.id for item in group.items} - self._cautious()
                self._excluded |= self._kept_ids()
        else:
            self._selection.discard(category_id)
        self._refresh_plan()

    def _on_item_changed(self, row: QTreeWidgetItem, column: int) -> None:
        if column != 0:
            return
        item_id = row.data(0, Qt.ItemDataRole.UserRole)
        if item_id in self._kept_ids() and row.checkState(0) == Qt.CheckState.Checked:
            self.info("warning", tr("decision.kept_hint"))
            QTimer.singleShot(0, self, self._refresh_plan)
            return
        only = self._only
        if (
            only is not None
            and only not in self._selection
            and row.checkState(0) == Qt.CheckState.Checked
        ):
            # Ticking one file of an unticked category selects that file alone.
            self._selection.add(only)
            group = self._groups[only]
            self._excluded |= {item.id for item in group.items}
            self._excluded.discard(item_id)
            self.cards[only].set_checked(True)
        elif row.checkState(0) == Qt.CheckState.Checked:
            self._excluded.discard(item_id)
        else:
            self._excluded.add(item_id)
        self._refresh_totals()

    def _listed_items(self) -> tuple[CleanItem, ...]:
        """Items of the ticked categories, whether or not individually ticked."""
        if self._result is None:
            return ()
        return self._result.items_for(self._selection)

    def _selected_items(self) -> tuple[CleanItem, ...]:
        skipped = self._excluded | self._kept_ids()
        return tuple(item for item in self._listed_items() if item.id not in skipped)

    def open_selected(self) -> None:
        rows = self.preview.selectedItems()
        if rows:
            open_in_explorer(rows[0].toolTip(0))

    # -- presentation ---------------------------------------------------
    def _refresh_plan(self) -> None:
        self._refresh_preview()
        self._refresh_totals()

    def _refresh_totals(self) -> None:
        items = self._selected_items()
        files = sum(item.file_count for item in items)
        self.selected_size.set_value(sum(item.size_bytes for item in items))
        self.selected_caption.setText(
            tr("cleaner.total_files", count=format_count(len(items)), files=format_count(files))
        )
        result = self._result
        self.found_label.setText(
            tr(
                "cleaner.scan_summary",
                size=format_bytes(result.total_bytes),
                count=result.category_count,
            )
            if result
            else tr("cleaner.plan_empty")
        )
        self.clean_button.setEnabled(bool(items) and not self._busy)
        self.ai_button.setEnabled(bool(items) and not self._busy and not self._advising)

    def _refresh_preview(self) -> None:
        self.preview.blockSignals(True)
        self.preview.clear()
        group = self._groups.get(self._only) if self._only else None
        if group is None or not group.has_items:
            self._only, group = None, None
        self.all_button.setVisible(group is not None)
        listed = group.items if group is not None else self._listed_items()
        # Files of an unticked category are shown, but none of them is selected.
        unticked = group is not None and self._only not in self._selection
        items = sorted(listed, key=lambda item: item.size_bytes, reverse=True)
        advice = self._advice
        for item in items[:PREVIEW_LIMIT]:
            verdict = advice.verdicts.get(item.id) if advice is not None else None
            level = verdict.final_risk if verdict else self._rule_risk(item)
            reason = verdict.reason if verdict else ""
            if item.id in self._opinions:
                opinion, sure = self._opinions[item.id]
                if (stricter := merge_verdict(level, opinion)) is not level:
                    level = stricter
                    reason = tr(
                        "ml.says", verdict=tr(f"risk.{opinion.value}"), percent=f"{sure:.0%}"
                    )
            if (mine := self._mine.get(item.id)) is not None:
                level = merge_verdict(level, mine)
                reason = tr("decision.yours", verdict=tr(f"risk.{mine.value}"))
            risk = level.value
            reason = reason or tr(f"risk.{risk}_desc")
            row = QTreeWidgetItem(
                [
                    shorten_path(item.path, parts=2),
                    format_bytes(item.size_bytes),
                    f"{RISK_ICONS.get(risk, '•')} {tr(f'risk.{risk}')}",
                    reason,
                ]
            )
            row.setData(0, Qt.ItemDataRole.UserRole, item.id)
            row.setFlags(row.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            row.setCheckState(
                0,
                Qt.CheckState.Unchecked
                if unticked or item.id in self._excluded
                else Qt.CheckState.Checked,
            )
            row.setToolTip(0, str(item.path))
            row.setToolTip(3, reason)
            row.setForeground(2, QColor(RISK_COLORS.get(risk, NEUTRAL)))
            self.preview.addTopLevelItem(row)
        self.preview.blockSignals(False)
        remaining = len(items) - PREVIEW_LIMIT
        self.preview_note.setText(
            tr("cleaner.preview_more", count=format_count(remaining)) if remaining > 0 else ""
        )
        self.stack.setCurrentIndex(1 if items else 0)
        self.explorer_button.setEnabled(False)

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.scan_button.setEnabled(not busy)
        self.clean_button.setEnabled(not busy and bool(self._selected_items()))
        self.ai_button.setEnabled(not busy and not self._advising and bool(self._selected_items()))
        self.select_safe_button.setEnabled(not busy)
        self.select_none_button.setEnabled(not busy)
        self.cancel_button.setVisible(busy)
        self.progress.setVisible(busy)
        self.preview.setEnabled(not busy)
        for card in self.cards.values():
            card.set_interactive(not busy)

    def refresh_action(self) -> None:
        self.start_scan()

    def cancel_action(self) -> None:
        if self._busy:
            self.cancel_operation()

    def retranslate(self) -> None:
        super().retranslate()
        self.ai_button.setToolTip(tr("ai.advice_only"))
        if self._advising:
            self.ai_button.setText(tr("cleaner.ai_analyzing"))
        self._set_headers()
        self.status_label.setText("")
        self._refresh_plan()
        for card in self.cards.values():
            card.retranslate()
