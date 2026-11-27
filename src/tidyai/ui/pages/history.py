"""History: past scans and changes, undo, audit log and report export."""

from __future__ import annotations

from pathlib import Path
from typing import cast

from PySide6.QtCore import Qt, QThreadPool
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QStackedWidget,
    QTreeWidgetItem,
    QWidget,
)
from qfluentwidgets import (
    FluentIcon,
    MessageBox,
    PrimaryPushButton,
    PushButton,
    SegmentedWidget,
    TreeWidget,
)

from tidyai.actions import OptimizerService
from tidyai.core import paths
from tidyai.core.container import Services
from tidyai.core.i18n import tr
from tidyai.core.utils import format_bytes, human_datetime, open_recycle_bin
from tidyai.reports import build_report, write_markdown, write_pdf
from tidyai.safety import UndoResult
from tidyai.ui.theme import SPACE_M
from tidyai.ui.widgets.cards import Card, EmptyState, Label, StatTile, translated
from tidyai.ui.widgets.page import Page, align_headers
from tidyai.ui.widgets.workers import Worker

TABS = ("changes", "scans", "audit")
TAB_KEYS = {
    "changes": "history.tab_activity",
    "scans": "history.tab_scans",
    "audit": "history.tab_audit",
}
HEADERS = {
    "changes": (
        "history.col_date",
        "history.col_action",
        "history.col_target",
        "history.col_status",
    ),
    "scans": (
        "history.col_date",
        "history.col_details",
        "history.col_freed",
        "history.col_status",
    ),
    "audit": (
        "history.col_date",
        "history.col_action",
        "history.col_target",
        "history.col_result",
        "history.col_actor",
    ),
}


class HistoryPage(Page):
    def __init__(self, services: Services, parent: QWidget | None = None) -> None:
        super().__init__("history.title", "history.subtitle", max_width=1360, parent=parent)
        self.services = services
        self._busy = False
        self.current = "changes"
        self._build_ui()
        self.refresh()

    def _build_ui(self) -> None:
        self.md_button = translated(PushButton(FluentIcon.DOCUMENT, ""), "history.export_md")
        self.md_button.clicked.connect(lambda: self.export("md"))
        self.pdf_button = translated(
            PrimaryPushButton(FluentIcon.SAVE_AS, ""), "history.export_pdf"
        )
        self.pdf_button.clicked.connect(lambda: self.export("pdf"))
        self.add_header_action(self.md_button)
        self.add_header_action(self.pdf_button)

        tiles = QHBoxLayout()
        tiles.setSpacing(SPACE_M)
        self.tile_freed = StatTile("history.tile_freed", FluentIcon.BROOM)
        self.tile_scans = StatTile("history.tile_scans", FluentIcon.SEARCH)
        self.tile_changes = StatTile("history.tile_changes", FluentIcon.HISTORY)
        for tile in (self.tile_freed, self.tile_scans, self.tile_changes):
            tiles.addWidget(tile, 1)
        self.body.addLayout(tiles)

        card = Card(padding=16)
        bar = QHBoxLayout()
        self.tabs = SegmentedWidget()
        for name in TABS:
            self.tabs.addItem(
                routeKey=name,
                text=tr(TAB_KEYS[name]),
                onClick=lambda _=False, value=name: self.show_tab(value),
            )
        self.tabs.setCurrentItem(self.current)
        bar.addWidget(self.tabs)
        bar.addStretch(1)
        self.undo_button = translated(PushButton(FluentIcon.RETURN, ""), "history.undo")
        self.undo_button.setEnabled(False)
        self.undo_button.clicked.connect(self.undo_selected)
        self.bin_button = translated(PushButton(FluentIcon.DELETE, ""), "history.open_bin")
        self.bin_button.clicked.connect(open_recycle_bin)
        bar.addWidget(self.bin_button)
        bar.addWidget(self.undo_button)
        card.content.addLayout(bar)

        self.stack = QStackedWidget()
        self.stack.setMinimumHeight(420)
        self.tables: dict[str, TreeWidget] = {}
        for name in TABS:
            table = TreeWidget()
            table.setRootIsDecorated(False)
            table.setColumnCount(len(HEADERS[name]))
            view = table.header()
            view.setStretchLastSection(False)
            for column in range(len(HEADERS[name])):
                view.setSectionResizeMode(
                    column,
                    QHeaderView.ResizeMode.Stretch
                    if column == (1 if name == "scans" else 2)
                    else QHeaderView.ResizeMode.ResizeToContents,
                )
            self.tables[name] = table
            self.stack.addWidget(table)
        self.tables["changes"].itemSelectionChanged.connect(self._update_undo)
        self.empty = EmptyState(FluentIcon.HISTORY, "history.empty_title", "history.empty_body")
        self.stack.addWidget(self.empty)
        card.content.addWidget(self.stack)
        card.content.addWidget(Label("history.recycle_hint", "caption", wrap=True))
        self.body.addWidget(card)
        self.body.addStretch(1)

    # -- data -------------------------------------------------------------
    def on_shown(self) -> None:
        self.refresh()

    def refresh(self) -> None:
        db = self.services.db
        for name, table in self.tables.items():
            table.setHeaderLabels([tr(key) for key in HEADERS[name]])
            align_headers(table)
            table.clear()

        actions = db.list_actions(limit=300)
        for action in actions:
            status_key = f"history.{action.status}"
            if action.kind == "cleanup" and action.status == "applied":
                forever = action.payload.get("permanent")
                status_key = "history.gone" if forever else "history.in_bin"
            row = QTreeWidgetItem(
                [
                    human_datetime(action.ts),
                    tr(f"history.action_{action.kind}"),
                    action.target,
                    tr(status_key),
                ]
            )
            row.setToolTip(2, action.target)
            row.setData(
                0,
                Qt.ItemDataRole.UserRole,
                action.id if action.undoable and action.status == "applied" else None,
            )
            self.tables["changes"].addTopLevelItem(row)

        scans = db.list_scans(limit=200)
        for scan in scans:
            self.tables["scans"].addTopLevelItem(
                QTreeWidgetItem(
                    [
                        human_datetime(scan.started_at),
                        tr(
                            "history.scan_details",
                            count=scan.item_count,
                            size=format_bytes(scan.total_size_bytes),
                        ),
                        format_bytes(scan.freed_bytes),
                        tr(f"history.status_{scan.status}"),
                    ]
                )
            )
        for entry in db.list_audit(limit=500):
            row = QTreeWidgetItem(
                [human_datetime(entry.ts), entry.action, entry.target, entry.result, entry.actor]
            )
            row.setToolTip(2, f"{entry.target}\n{entry.detail}")
            self.tables["audit"].addTopLevelItem(row)

        self.tile_freed.set_value(format_bytes(sum(scan.freed_bytes for scan in scans)))
        self.tile_scans.set_value(str(len(scans)))
        self.tile_changes.set_value(str(len(actions)))
        self.show_tab(self.current)

    def show_tab(self, name: str) -> None:
        self.current = name
        self.tabs.setCurrentItem(name)
        table = self.tables[name]
        self.stack.setCurrentWidget(table if table.topLevelItemCount() else self.empty)
        self.undo_button.setVisible(name == "changes")
        self.bin_button.setVisible(name == "changes")
        self._update_undo()

    def _selected_action(self) -> int | None:
        rows = self.tables["changes"].selectedItems()
        value = rows[0].data(0, Qt.ItemDataRole.UserRole) if rows else None
        return None if value is None else int(value)

    def _update_undo(self) -> None:
        self.undo_button.setEnabled(self._selected_action() is not None and not self._busy)

    # -- undo ---------------------------------------------------------------
    def _service(self) -> OptimizerService:
        if self.services.optimizer is not None:
            return cast(OptimizerService, self.services.optimizer)
        return OptimizerService(self.services.db)

    def undo_selected(self) -> None:
        action_id = self._selected_action()
        if action_id is None or self._busy:
            return
        box = MessageBox(tr("dialog.undo_title"), tr("history.undo_confirm"), self.window())
        if not box.exec():
            return
        self._busy = True
        self._update_undo()
        worker = Worker(self._service().undo, action_id)
        worker.signals.finished.connect(self._on_undone)
        worker.signals.failed.connect(self._on_failed)
        QThreadPool.globalInstance().start(worker)

    def _on_undone(self, payload: object) -> None:
        result = cast(UndoResult, payload)
        self._busy = False
        self.refresh()
        if result.ok:
            self.info("success", tr("history.undo_done"))
        else:
            self.info("error", tr("history.undo_failed", error=result.message))

    def _on_failed(self, message: str) -> None:
        self._busy = False
        self.refresh()
        self.info("error", message)

    # -- reports --------------------------------------------------------------
    def export(self, kind: str) -> None:
        paths.reports_dir().mkdir(parents=True, exist_ok=True)
        suggestion = paths.reports_dir() / f"tidyai-report.{kind}"
        target, _ = QFileDialog.getSaveFileName(
            self,
            tr("history.export_pdf" if kind == "pdf" else "history.export_md"),
            str(suggestion),
            "PDF (*.pdf)" if kind == "pdf" else "Markdown (*.md)",
        )
        if target:
            self.export_to(kind, Path(target))

    def export_to(self, kind: str, target: Path) -> None:
        services = self.services

        def run() -> Path:
            snapshot = None
            entries = []
            try:
                collector = services.get_collector()
                snapshot = collector.refresh_live(collector.collect_static())
                entries = services.startup_entries(include_tasks=False, check_exists=False)
            except Exception:
                snapshot = None
            data = build_report(services.db, snapshot, entries)
            writer = write_pdf if kind == "pdf" else write_markdown
            writer(data, target)
            services.db.add_report(kind, str(target))
            return target

        self.md_button.setEnabled(False)
        self.pdf_button.setEnabled(False)
        worker = Worker(run)
        worker.signals.finished.connect(self._on_exported)
        worker.signals.failed.connect(self._on_export_failed)
        QThreadPool.globalInstance().start(worker)

    def _on_exported(self, path: object) -> None:
        self.md_button.setEnabled(True)
        self.pdf_button.setEnabled(True)
        self.info("success", tr("history.report_saved", path=str(path)))

    def _on_export_failed(self, message: str) -> None:
        self.md_button.setEnabled(True)
        self.pdf_button.setEnabled(True)
        self.info("error", tr("history.report_failed", error=message))

    def refresh_action(self) -> None:
        self.refresh()

    def retranslate(self) -> None:
        super().retranslate()
        for name in TABS:
            self.tabs.widget(name).setText(tr(TAB_KEYS[name]))
        self.refresh()
