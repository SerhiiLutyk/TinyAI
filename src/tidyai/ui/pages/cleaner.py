"""Cleaner page — scan, review, dry-run and execute safe cleanup."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import cast

from PySide6.QtCore import Qt, QThreadPool, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QHBoxLayout,
    QHeaderView,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CheckBox,
    FluentIcon,
    InfoBar,
    InfoBarPosition,
    MessageBox,
    PrimaryPushButton,
    ProgressBar,
    PushButton,
    StrongBodyLabel,
)

from tidyai.ai import Advice, AiAdvisor, Candidate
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
from tidyai.core.events import CleanProgress, ScanProgress
from tidyai.core.i18n import tr
from tidyai.core.utils import format_bytes, format_count, shorten_path
from tidyai.safety import RiskLevel
from tidyai.ui.theme import RISK_COLORS, SPACE_M, SPACE_S, accent_text, subtle_text
from tidyai.ui.widgets.cards import GlassCard, IconBadge, RiskBadge, StatTile
from tidyai.ui.widgets.page import Page, SectionTitle
from tidyai.ui.widgets.payload_dialog import confirm_payload
from tidyai.ui.widgets.workers import ProgressWorker, Worker

PREVIEW_LIMIT = 100


class CategoryCard(GlassCard):
    """One selectable scan category with size, count and risk badge."""

    toggled = Signal(str, bool)

    def __init__(self, category: CleanCategory, parent: QWidget | None = None) -> None:
        super().__init__(parent, padding=14)
        self.category = category
        self._group: CleanGroup | None = None
        self._interactive = True
        self.setMinimumHeight(78)

        row = QHBoxLayout()
        row.setSpacing(12)
        self.checkbox = CheckBox()
        self.checkbox.setChecked(False)
        self.checkbox.setEnabled(False)
        self.checkbox.toggled.connect(self._on_toggled)
        row.addWidget(self.checkbox, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(IconBadge(category.glyph, size=36), 0, Qt.AlignmentFlag.AlignTop)

        texts = QVBoxLayout()
        texts.setSpacing(2)
        title_row = QHBoxLayout()
        title_row.setSpacing(SPACE_S)
        self.title_label = BodyLabel(tr(category.title_key))
        self.title_label.setStyleSheet("font-size: 15px; font-weight: 600;")
        self.risk_badge = RiskBadge(category.risk.value)
        title_row.addWidget(self.title_label, 0)
        title_row.addWidget(self.risk_badge, 0)
        title_row.addStretch(1)
        if category.requires_admin:
            self.admin_label = CaptionLabel(tr("cleaner.admin_note"))
            self.admin_label.setStyleSheet(f"color: {subtle_text()};")
            title_row.addWidget(self.admin_label, 0)
        else:
            self.admin_label = None
        texts.addLayout(title_row)
        self.description_label = CaptionLabel(tr(category.description_key))
        self.description_label.setWordWrap(True)
        self.description_label.setStyleSheet(f"color: {subtle_text()};")
        texts.addWidget(self.description_label)
        row.addLayout(texts, 1)

        values = QVBoxLayout()
        values.setSpacing(0)
        self.size_label = StrongBodyLabel("—")
        self.size_label.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.size_label.setStyleSheet("font-size: 17px; font-weight: 600;")
        self.count_label = CaptionLabel("")
        self.count_label.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.count_label.setStyleSheet(f"color: {subtle_text()};")
        values.addWidget(self.size_label)
        values.addWidget(self.count_label)
        row.addLayout(values, 0)
        self.content.addLayout(row)

    def _on_toggled(self, checked: bool) -> None:
        self.toggled.emit(self.category.id, checked)

    def set_group(self, group: CleanGroup | None) -> None:
        self._group = group
        if group is None:
            self.size_label.setText("—")
            self.count_label.setText("")
            self.checkbox.setEnabled(False)
            return
        self.size_label.setText(format_bytes(group.total_bytes) if group.has_items else "—")
        if group.has_items:
            self.count_label.setText(tr("common.files", count=format_count(group.file_count)))
        elif group.available:
            self.count_label.setText("0")
        else:
            self.count_label.setText(tr("cleaner.not_available"))
        self.checkbox.setEnabled(group.has_items and self._interactive)
        self.setToolTip(
            "\n".join(
                [
                    tr(self.category.description_key),
                    *[f"{tr('cleaner.path')}: {item.path}" for item in group.items[:5]],
                ]
            )
        )

    def set_interactive(self, interactive: bool) -> None:
        self._interactive = interactive
        self.checkbox.setEnabled(bool(self._group and self._group.has_items) and interactive)

    def set_checked(self, checked: bool) -> None:
        self.checkbox.blockSignals(True)
        self.checkbox.setChecked(checked)
        self.checkbox.blockSignals(False)

    def retranslate(self) -> None:
        self.title_label.setText(tr(self.category.title_key))
        self.description_label.setText(tr(self.category.description_key))
        self.risk_badge.set_risk(self.category.risk.value)
        if self.admin_label is not None:
            self.admin_label.setText(tr("cleaner.admin_note"))
        self.set_group(self._group)


class CleanerPage(Page):
    def __init__(self, services: Services, parent: QWidget | None = None) -> None:
        super().__init__("cleaner.title", "cleaner.subtitle", parent=parent)
        self.services = services
        injected = services.cleaner
        self.service: CleanerService = (
            cast(CleanerService, injected) if injected is not None else self._default_service()
        )
        self.categories = tuple(self.service.scanner.categories)
        self._result: ScanResult | None = None
        self._groups: dict[str, CleanGroup] = {}
        self._selection: set[str] = set()
        self._advice: Advice | None = None
        self._advising = False
        self._busy = False
        self._scanning = False
        self._cleaning = False
        self._last_permanent = False
        self._cancel = threading.Event()
        self.cards: dict[str, CategoryCard] = {}
        self._build_ui()
        self._populate_cards()

    def _default_service(self) -> CleanerService:
        environment = CleanEnvironment.defaults()
        config = self.services.config
        categories = build_categories(
            environment,
            enabled=config.scan.enabled_categories or None,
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
        )

    # -- UI construction ------------------------------------------------
    def _build_ui(self) -> None:
        self.scan_button = PrimaryPushButton(FluentIcon.SEARCH, tr("cleaner.scan"))
        self.scan_button.setMinimumHeight(36)
        self.scan_button.clicked.connect(self.start_scan)
        self.add_header_action(self.scan_button)

        tiles = QHBoxLayout()
        tiles.setSpacing(SPACE_M)
        self.tile_junk = StatTile("cleaner.tile_junk", "◍")
        self.tile_files = StatTile("cleaner.tile_files", "▤")
        self.tile_selected = StatTile("cleaner.tile_selected", "✓")
        self.tile_categories = StatTile("cleaner.tile_categories", "▦")
        for tile in (self.tile_junk, self.tile_files, self.tile_selected, self.tile_categories):
            tiles.addWidget(tile, 1)
        self.body.addLayout(tiles)

        columns = QHBoxLayout()
        columns.setSpacing(SPACE_M)
        left = QVBoxLayout()
        left.setSpacing(SPACE_S)
        left.addWidget(SectionTitle("cleaner.categories"))
        hint = CaptionLabel(tr("cleaner.categories_hint"))
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color: {subtle_text()};")
        left.addWidget(hint)
        self._cards_layout = QVBoxLayout()
        self._cards_layout.setSpacing(SPACE_S)
        left.addLayout(self._cards_layout)
        left.addStretch(1)
        columns.addLayout(left, 3)

        right = QVBoxLayout()
        right.setSpacing(SPACE_M)
        right.addWidget(self._build_plan_card())
        right.addWidget(self._build_preview_card(), 1)
        columns.addLayout(right, 2)
        self.body.addLayout(columns, 1)

    def _build_plan_card(self) -> GlassCard:
        card = GlassCard(padding=20)
        title = BodyLabel(tr("cleaner.plan_title"))
        title.setStyleSheet("font-size: 16px; font-weight: 600;")
        card.content.addWidget(title)

        self.selected_size = StrongBodyLabel("0 B")
        self.selected_size.setStyleSheet(
            f"font-size: 30px; font-weight: 600; color: {accent_text()};"
        )
        card.content.addWidget(self.selected_size)
        self.selected_caption = CaptionLabel("")
        self.selected_caption.setStyleSheet(f"color: {subtle_text()};")
        card.content.addWidget(self.selected_caption)

        note = CaptionLabel(tr("cleaner.bin_note"))
        note.setWordWrap(True)
        note.setStyleSheet(f"color: {subtle_text()};")
        card.content.addWidget(note)

        self.dry_check = CheckBox(tr("cleaner.dry_run"))
        self.dry_check.setChecked(False)
        card.content.addWidget(self.dry_check)

        self.permanent_check = CheckBox(tr("cleaner.permanent"))
        self.permanent_check.setToolTip(tr("cleaner.permanent_warning"))
        self.permanent_check.setVisible(self.services.config.safety.permanent_delete)
        card.content.addWidget(self.permanent_check)

        self.progress = ProgressBar()
        self.progress.setVisible(False)
        card.content.addWidget(self.progress)

        self.status_label = CaptionLabel("")
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet(f"color: {subtle_text()};")
        card.content.addWidget(self.status_label)
        card.content.addStretch(1)

        selection_row = QHBoxLayout()
        selection_row.setSpacing(SPACE_S)
        self.select_safe_button = PushButton(tr("cleaner.select_all"))
        self.select_safe_button.clicked.connect(self.select_safe)
        self.select_none_button = PushButton(tr("cleaner.select_none"))
        self.select_none_button.clicked.connect(self.select_none)
        selection_row.addWidget(self.select_safe_button)
        selection_row.addWidget(self.select_none_button)
        selection_row.addStretch(1)
        card.content.addLayout(selection_row)

        self.ai_button = PushButton(FluentIcon.ROBOT, tr("cleaner.ai_analyze"))
        self.ai_button.setMinimumHeight(34)
        self.ai_button.setToolTip(tr("ai.advice_only"))
        self.ai_button.setEnabled(False)
        self.ai_button.clicked.connect(self.analyze_with_ai)
        card.content.addWidget(self.ai_button)

        self.clean_button = PrimaryPushButton(FluentIcon.BROOM, tr("cleaner.clean_now"))
        self.clean_button.setMinimumHeight(38)
        self.clean_button.setEnabled(False)
        self.clean_button.clicked.connect(self.clean_now)
        card.content.addWidget(self.clean_button)
        self.cancel_button = PushButton(tr("cleaner.cancel"))
        self.cancel_button.setVisible(False)
        self.cancel_button.clicked.connect(self.cancel_operation)
        card.content.addWidget(self.cancel_button)
        return card

    def _build_preview_card(self) -> GlassCard:
        card = GlassCard(padding=16)
        card.setMinimumHeight(240)
        header = QHBoxLayout()
        title = BodyLabel(tr("cleaner.preview_title"))
        title.setStyleSheet("font-size: 15px; font-weight: 600;")
        header.addWidget(title)
        header.addStretch(1)
        self.preview_note = CaptionLabel("")
        self.preview_note.setStyleSheet(f"color: {subtle_text()};")
        header.addWidget(self.preview_note)
        card.content.addLayout(header)
        self.preview = QTreeWidget()
        self.preview.setHeaderLabels(
            [
                tr("cleaner.path"),
                tr("cleaner.col_size"),
                tr("cleaner.col_risk"),
                tr("cleaner.col_reason"),
            ]
        )
        self.preview.setRootIsDecorated(False)
        self.preview.setSelectionMode(QTreeWidget.SelectionMode.NoSelection)
        self.preview.setMinimumHeight(190)
        header_view = self.preview.header()
        header_view.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header_view.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header_view.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header_view.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        card.content.addWidget(self.preview, 1)
        return card

    def _populate_cards(self) -> None:
        for category in self.categories:
            card = CategoryCard(category)
            card.toggled.connect(self._on_category_toggled)
            self.cards[category.id] = card
            self._cards_layout.addWidget(card)

    # -- scanning -------------------------------------------------------
    def start_scan(self) -> None:
        if self._busy:
            return
        self._scanning = True
        self._cancel = threading.Event()
        self._set_busy(True)
        self.status_label.setText(tr("cleaner.scanning_note"))
        self.progress.setVisible(True)
        self.progress.setRange(0, 0)
        worker = ProgressWorker(self.service.scan, cancel=self._cancel)
        worker.signals.progress.connect(self._on_scan_progress)
        worker.signals.finished.connect(self._on_scan_finished)
        worker.signals.failed.connect(self._on_scan_failed)
        QThreadPool.globalInstance().start(worker)

    def _on_scan_progress(self, payload: object) -> None:
        if not isinstance(payload, ScanProgress):
            return
        if payload.total > 0:
            self.progress.setRange(0, payload.total)
            self.progress.setValue(payload.done)
        else:
            self.progress.setRange(0, 0)
        if payload.category:
            self.status_label.setText(tr("cleaner.scan_running", category=tr(payload.category)))

    def _on_scan_finished(self, result: object) -> None:
        self._scanning = False
        self._set_busy(False)
        if not isinstance(result, ScanResult):
            self._on_scan_failed("invalid scan result")
            return
        self._result = result
        self._advice = None
        self._groups = {group.category_id: group for group in result.groups}
        self._selection = {
            group.category_id for group in result.groups if group.default_on and group.has_items
        }
        for category_id, card in self.cards.items():
            card.set_group(self._groups.get(category_id))
            card.set_checked(category_id in self._selection)
        self._refresh_plan()
        if result.cancelled:
            self.info("warning", tr("cleaner.cancelled"))
            return
        self.status_label.setText(
            tr(
                "cleaner.scan_summary",
                size=format_bytes(result.total_bytes),
                count=result.category_count,
            )
        )
        InfoBar.success(
            title=tr("common.success"),
            content=tr(
                "cleaner.scan_finished",
                count=format_count(result.item_count),
                size=format_bytes(result.total_bytes),
            ),
            parent=self.window(),
            position=InfoBarPosition.TOP_RIGHT,
            duration=3500,
        )

    def _on_scan_failed(self, message: str) -> None:
        self._scanning = False
        self._set_busy(False)
        self.status_label.setText("")
        InfoBar.error(
            title=tr("common.error"),
            content=tr("cleaner.scan_failed", message=message),
            parent=self.window(),
            position=InfoBarPosition.TOP_RIGHT,
            duration=5000,
        )

    # -- cleaning -------------------------------------------------------
    def clean_now(self) -> None:
        if self._busy or self._result is None:
            return
        items = self._selected_items()
        if not items:
            self.info("warning", tr("cleaner.no_category_selected"))
            return
        dry_run = self.dry_check.isChecked()
        permanent = self.permanent_check.isVisible() and self.permanent_check.isChecked()
        if not dry_run:
            content = "\n\n".join(
                [
                    tr("cleaner.confirm_intro"),
                    tr(
                        "cleaner.confirm_counts",
                        count=format_count(len(items)),
                        size=format_bytes(sum(item.size_bytes for item in items)),
                    ),
                    tr("cleaner.permanent_warning") if permanent else tr("cleaner.confirm_note"),
                ]
            )
            box = MessageBox(tr("cleaner.confirm_title"), content, self.window())
            if not box.exec():
                return
        self._start_clean(dry_run=dry_run, permanent=permanent)

    def _start_clean(self, *, dry_run: bool, permanent: bool) -> None:
        if self._result is None:
            return
        self._cleaning = True
        self._last_permanent = permanent
        self._cancel = threading.Event()
        self._set_busy(True)
        self.status_label.setText(tr("cleaner.cleaning"))
        self.progress.setValue(0)
        worker = ProgressWorker(
            self.service.clean,
            self._result,
            sorted(self._selection),
            dry_run=dry_run,
            permanent=permanent,
            cancel=self._cancel,
        )
        worker.signals.progress.connect(self._on_clean_progress)
        worker.signals.finished.connect(self._on_clean_finished)
        worker.signals.failed.connect(self._on_clean_failed)
        QThreadPool.globalInstance().start(worker)

    def _on_clean_progress(self, payload: object) -> None:
        if not isinstance(payload, CleanProgress):
            return
        if payload.total > 0:
            self.progress.setRange(0, payload.total)
            self.progress.setValue(payload.done)
        if payload.current:
            self.status_label.setText(f"{tr('cleaner.cleaning')}  {Path(payload.current).name}")

    def _on_clean_finished(self, report: object) -> None:
        self._cleaning = False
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
            for category_id, card in self.cards.items():
                card.set_checked(category_id in self._selection)
        self._refresh_plan()

        if report.dry_run:
            self.info(
                "info",
                tr(
                    "cleaner.dry_run_done",
                    count=format_count(report.deleted),
                    size=format_bytes(report.freed_bytes),
                ),
            )
        elif report.cancelled:
            self.info("warning", tr("cleaner.cancelled"))
        elif report.deleted:
            content = (
                tr(
                    "cleaner.result_perm",
                    count=format_count(report.deleted),
                    size=format_bytes(report.freed_bytes),
                )
                if self._last_permanent
                else tr(
                    "cleaner.result_body",
                    count=format_count(report.deleted),
                    size=format_bytes(report.freed_bytes),
                )
            )
            InfoBar.success(
                title=tr("cleaner.result_title"),
                content=content,
                parent=self.window(),
                position=InfoBarPosition.TOP_RIGHT,
                duration=5000,
            )
        if report.restore_point is not None and not report.restore_point.created:
            self.info("warning", tr("cleaner.restore_point_failed"))
        if report.errors:
            self.info(
                "warning",
                tr("cleaner.skipped_protected", count=format_count(report.skipped)),
            )
        self.status_label.setText(
            tr(
                "cleaner.cleaned_summary",
                count=format_count(report.deleted),
                size=format_bytes(report.freed_bytes),
            )
            if report.deleted
            else ""
        )

    def _on_clean_failed(self, message: str) -> None:
        self._cleaning = False
        self._set_busy(False)
        self.status_label.setText("")
        InfoBar.error(
            title=tr("common.error"),
            content=tr("cleaner.clean_failed", message=message),
            parent=self.window(),
            position=InfoBarPosition.TOP_RIGHT,
            duration=5000,
        )

    def cancel_operation(self) -> None:
        self._cancel.set()
        self.status_label.setText(tr("cleaner.cancelled"))

    # -- AI review ------------------------------------------------------
    def _candidates(self) -> tuple[Candidate, ...]:
        items = self._selected_items()
        candidates: list[Candidate] = []
        for item in items:
            group = self._groups.get(item.category_id)
            try:
                candidates.append(
                    Candidate(
                        id=item.id,
                        label=(item.path.name or str(item.path))[:120],
                        folder=shorten_path(item.path.parent, parts=3)[:160],
                        size_bytes=item.size_bytes,
                        file_count=item.file_count,
                        rule_risk=group.risk if group is not None else RiskLevel.REVIEW,
                        kind="junk",
                    )
                )
            except ValueError:  # pragma: no cover - defensive against odd names
                continue
        return tuple(candidates)

    def analyze_with_ai(self) -> None:
        if self._busy or self._result is None:
            return
        candidates = self._candidates()
        if not candidates:
            self.info("warning", tr("cleaner.no_category_selected"))
            return
        advisor = cast(AiAdvisor, self.services.advisor or self.services.build_advisor())
        language = self.services.config.ui.language
        if self.services.config.llm.always_preview:
            prompt = advisor.preview(candidates, language=language, task="junk")
            if prompt is None:
                self.info("warning", tr("cleaner.ai_privacy"))
                return
            if not confirm_payload(prompt, self.window()):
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
        self.ai_button.setEnabled(not self._busy)
        if not isinstance(advice, Advice):
            self._on_advice_failed("invalid advice result")
            return
        if not advice.used:
            self._advice = None
            self._refresh_preview()
            self.info("warning", tr("cleaner.ai_failed"))
            self.status_label.setText(advice.error or tr("cleaner.ai_failed"))
            return
        self._advice = advice
        self._refresh_preview()
        done = tr("cleaner.ai_done", count=len(advice.verdicts))
        self.status_label.setText(advice.summary or done)
        InfoBar.success(
            title=tr("common.success"),
            content=tr("cleaner.ai_done", count=len(advice.verdicts)),
            parent=self.window(),
            position=InfoBarPosition.TOP_RIGHT,
            duration=4000,
        )

    def _on_advice_failed(self, message: str) -> None:
        self._advising = False
        self.ai_button.setText(tr("cleaner.ai_analyze"))
        self.ai_button.setEnabled(not self._busy)
        self._advice = None
        self._refresh_preview()
        self.info("warning", f"{tr('cleaner.ai_failed')} {message}")

    # -- selection ------------------------------------------------------
    def select_safe(self) -> None:
        self._selection = {
            category_id
            for category_id, group in self._groups.items()
            if group.risk is RiskLevel.SAFE and group.has_items
        }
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
        else:
            self._selection.discard(category_id)
        self._refresh_plan()

    def _selected_items(self) -> tuple[CleanItem, ...]:
        if self._result is None:
            return ()
        return self._result.items_for(self._selection)

    # -- presentation ---------------------------------------------------
    def _refresh_plan(self) -> None:
        items = self._selected_items()
        total = sum(item.size_bytes for item in items)
        files = sum(item.file_count for item in items)
        selected_groups = [
            group for group in self._groups.values() if group.category_id in self._selection
        ]
        self.selected_size.setText(format_bytes(total))
        self.selected_caption.setText(
            tr(
                "cleaner.selected_categories",
                count=format_count(len(selected_groups)),
            )
            + " · "
            + tr("common.files", count=format_count(files))
        )
        result = self._result
        self.tile_junk.set_value(format_bytes(result.total_bytes) if result else "—")
        self.tile_files.set_value(format_count(result.file_count) if result else "—")
        self.tile_selected.set_value(format_bytes(total))
        self.tile_categories.set_value(format_count(result.category_count) if result else "—")
        self.clean_button.setEnabled(bool(items) and not self._busy)
        self.ai_button.setEnabled(bool(items) and not self._busy and not self._advising)
        self._refresh_preview()
        if not items and result is None:
            self.status_label.setText(tr("cleaner.plan_empty"))

    def _refresh_preview(self) -> None:
        self.preview.clear()
        items = list(self._selected_items())
        if not items:
            self.preview_note.setText("")
            return
        items.sort(key=lambda item: item.size_bytes, reverse=True)
        shown = items[:PREVIEW_LIMIT]
        advice = self._advice
        for item in shown:
            group = self._groups.get(item.category_id)
            rule_risk = group.risk if group is not None else RiskLevel.REVIEW
            verdict = advice.verdicts.get(item.id) if advice is not None else None
            risk = verdict.final_risk.value if verdict is not None else rule_risk.value
            reason = verdict.reason if verdict is not None else ""
            row = QTreeWidgetItem(
                [
                    shorten_path(item.path, parts=2),
                    format_bytes(item.size_bytes),
                    tr(f"risk.{risk}"),
                    reason,
                ]
            )
            row.setToolTip(0, str(item.path))
            row.setToolTip(3, reason)
            row.setForeground(2, QColor(RISK_COLORS.get(risk, "#8A949E")))
            self.preview.addTopLevelItem(row)
        remaining = len(items) - len(shown)
        self.preview_note.setText(
            tr("cleaner.preview_more", count=format_count(remaining)) if remaining else ""
        )

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.scan_button.setEnabled(not busy)
        self.clean_button.setEnabled(not busy and bool(self._selected_items()))
        self.ai_button.setEnabled(not busy and not self._advising and bool(self._selected_items()))
        self.select_safe_button.setEnabled(not busy)
        self.select_none_button.setEnabled(not busy)
        self.cancel_button.setVisible(busy)
        self.progress.setVisible(busy)
        for card in self.cards.values():
            card.set_interactive(not busy)

    def info(self, level: str, message: str) -> None:
        kwargs = {
            "title": tr("common.warning") if level == "warning" else tr("common.details"),
            "content": message,
            "parent": self.window(),
            "position": InfoBarPosition.TOP_RIGHT,
            "duration": 4500,
        }
        if level == "warning":
            InfoBar.warning(**kwargs)
        else:
            InfoBar.info(**kwargs)

    def retranslate(self) -> None:
        super().retranslate()
        self.scan_button.setText(tr("cleaner.scan"))
        self.selected_caption.setText(self.selected_caption.text())
        self.select_safe_button.setText(tr("cleaner.select_all"))
        self.select_none_button.setText(tr("cleaner.select_none"))
        self.clean_button.setText(tr("cleaner.clean_now"))
        self.cancel_button.setText(tr("cleaner.cancel"))
        self.dry_check.setText(tr("cleaner.dry_run"))
        self.permanent_check.setText(tr("cleaner.permanent"))
        self.ai_button.setText(
            tr("cleaner.ai_analyzing") if self._advising else tr("cleaner.ai_analyze")
        )
        self.preview.setHeaderLabels(
            [
                tr("cleaner.path"),
                tr("cleaner.col_size"),
                tr("cleaner.col_risk"),
                tr("cleaner.col_reason"),
            ]
        )
        self._refresh_preview()
        for card in self.cards.values():
            card.retranslate()
