"""Disk page: where the space went, and a chat about any file or folder."""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path
from typing import cast

import psutil
from PySide6.QtCore import Qt, QThreadPool, QTimer
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QScrollArea,
    QStackedWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    ComboBox,
    FluentIcon,
    IndeterminateProgressBar,
    LineEdit,
    MessageBox,
    PrimaryPushButton,
    PushButton,
    SegmentedWidget,
    TreeWidget,
)

from tidyai.ai.plan import FileAnswer, build_explain_prompt
from tidyai.analyzer import AnalyzerService, DeleteCheck, DiskNode, DiskScan
from tidyai.analyzer.scan import AnalyzeProgress, remove_node, scan_tree
from tidyai.core.container import Services
from tidyai.core.i18n import tr
from tidyai.core.utils import format_bytes, format_count, open_in_explorer
from tidyai.ui.theme import SPACE_M, SPACE_S
from tidyai.ui.widgets.admin import AdminButton
from tidyai.ui.widgets.cards import Card, Label, RiskBadge, clear_layout, translated
from tidyai.ui.widgets.page import Page
from tidyai.ui.widgets.payload_dialog import confirm_payload
from tidyai.ui.widgets.treemap import TreemapWidget
from tidyai.ui.widgets.workers import ProgressWorker, Worker

TABS = ("folder", "largest", "types")
QUICK = ("analyzer.q_what", "analyzer.q_delete", "analyzer.q_free")
LIST_LIMIT = 300


def default_targets() -> list[str]:
    """Fixed drives, as places to analyse."""
    try:
        partitions = psutil.disk_partitions(all=False)
    except OSError:
        return []
    return [part.mountpoint for part in partitions if "cdrom" not in part.opts and part.fstype]


class AnalyzerPage(Page):
    def __init__(self, services: Services, parent: QWidget | None = None) -> None:
        super().__init__("analyzer.title", "analyzer.subtitle", scroll=False, parent=parent)
        self.services = services
        self.service: AnalyzerService = (
            cast(AnalyzerService, services.analyzer)
            if services.analyzer is not None
            else AnalyzerService(services.db)
        )
        self.scan: DiskScan | None = None
        self.folder: DiskNode | None = None
        self.current: DiskNode | None = None
        self.tab = "folder"
        self._busy = False
        self._asking = False
        self._cancel = threading.Event()
        self._histories: dict[str, list[tuple[str, str]]] = {}
        self._build_ui()
        self._show_item(None)

    # -- UI -----------------------------------------------------------------
    def _build_ui(self) -> None:
        self.admin = AdminButton(self.services)
        self.add_header_action(self.admin)
        toolbar = QHBoxLayout()
        toolbar.setSpacing(SPACE_S)
        self.target = ComboBox()
        self.target.setMinimumWidth(200)
        self.target.setMaximumWidth(420)
        for path in default_targets():
            self.target.addItem(path, userData=path)
        toolbar.addWidget(self.target, 1)
        self.browse_button = translated(PushButton(FluentIcon.FOLDER, ""), "analyzer.choose")
        self.browse_button.clicked.connect(self.choose_folder)
        toolbar.addWidget(self.browse_button)
        self.scan_button = translated(PrimaryPushButton(FluentIcon.SEARCH, ""), "analyzer.scan")
        self.scan_button.clicked.connect(self.start_scan)
        toolbar.addWidget(self.scan_button)
        self.cancel_button = translated(PushButton(FluentIcon.CLOSE, ""), "common.cancel")
        self.cancel_button.setVisible(False)
        self.cancel_button.clicked.connect(self._cancel_scan)
        toolbar.addWidget(self.cancel_button)
        toolbar.addStretch(1)
        self.body.addLayout(toolbar)
        self.body.setSpacing(SPACE_S + 2)

        self.status_label = Label("analyzer.start_hint", "muted", wrap=True)
        self.status_label.setProperty("i18n", None)
        self.body.addWidget(self.status_label)
        self.progress = IndeterminateProgressBar(start=False)
        self.progress.setVisible(False)
        self.body.addWidget(self.progress)

        columns = QHBoxLayout()
        columns.setSpacing(SPACE_M)
        columns.addLayout(self._build_browser(), 3)
        columns.addWidget(self._build_inspector(), 0)
        self.body.addLayout(columns, 1)

    def _build_browser(self) -> QVBoxLayout:
        column = QVBoxLayout()
        column.setSpacing(SPACE_S)
        path_row = QHBoxLayout()
        self.up_button = translated(PushButton(FluentIcon.UP, ""), "analyzer.up")
        self.up_button.setEnabled(False)
        self.up_button.clicked.connect(self.go_up)
        path_row.addWidget(self.up_button)
        self.path_label = Label(role="strong", wrap=True)
        path_row.addWidget(self.path_label, 1)
        column.addLayout(path_row)
        self.treemap = TreemapWidget()
        self.treemap.selected.connect(self.select)
        self.treemap.opened.connect(self.open_folder)
        self.treemap.setMinimumHeight(130)
        column.addWidget(self.treemap, 2)
        self.tabs = SegmentedWidget()
        for name in TABS:
            self.tabs.addItem(
                routeKey=name,
                text=tr(f"analyzer.tab_{name}"),
                onClick=lambda _=False, value=name: self.show_tab(value),
            )
        self.tabs.setCurrentItem(self.tab)
        column.addWidget(self.tabs)
        self.stack = QStackedWidget()
        self.tables: dict[str, TreeWidget] = {}
        for name in TABS:
            table = TreeWidget()
            table.setRootIsDecorated(False)
            table.setColumnCount(3)
            view = table.header()
            view.setStretchLastSection(False)
            view.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
            view.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
            view.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
            table.setColumnWidth(1, 90)
            table.setColumnWidth(2, 104)
            table.itemSelectionChanged.connect(lambda value=name: self._on_row(value))
            table.itemDoubleClicked.connect(lambda row, _column: self._on_double(row))
            self.tables[name] = table
            self.stack.addWidget(table)
        self.stack.setMinimumHeight(110)
        column.addWidget(self.stack, 3)
        self._set_headers()
        return column

    def _build_inspector(self) -> Card:
        card = Card(padding=16)
        card.setFixedWidth(370)
        self.name_label = Label(role="heading", wrap=True)
        card.content.addWidget(self.name_label)
        self.meta_label = Label(role="caption", wrap=True)
        card.content.addWidget(self.meta_label)
        badge_row = QHBoxLayout()
        self.badge = RiskBadge("review")
        badge_row.addWidget(self.badge)
        badge_row.addStretch(1)
        card.content.addLayout(badge_row)
        self.note_label = Label(role="muted", wrap=True)
        card.content.addWidget(self.note_label)
        buttons = QHBoxLayout()
        buttons.setSpacing(SPACE_S)
        self.explorer_button = translated(
            PushButton(FluentIcon.FOLDER, ""), "common.open_in_explorer"
        )
        self.explorer_button.clicked.connect(self.open_current)
        self.delete_button = translated(PushButton(FluentIcon.DELETE, ""), "analyzer.recycle")
        self.delete_button.clicked.connect(self.recycle_current)
        buttons.addWidget(self.explorer_button)
        buttons.addWidget(self.delete_button)
        card.content.addLayout(buttons)
        self.blocked_label = Label(role="caption", wrap=True)
        card.content.addWidget(self.blocked_label)

        scroll = QScrollArea()
        scroll.setObjectName("pageScroll")
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.viewport().setAutoFillBackground(False)
        holder = QWidget()
        holder.setObjectName("transparent")
        self._chat = QVBoxLayout(holder)
        self._chat.setContentsMargins(0, 0, 4, 0)
        self._chat.setSpacing(SPACE_S)
        self._chat.addStretch(1)
        scroll.setWidget(holder)
        holder.setAutoFillBackground(False)
        self.chat_scroll = scroll
        scroll.setMinimumHeight(0)
        card.content.addWidget(scroll, 1)

        self.chips: list[PushButton] = []
        chip_column = QVBoxLayout()
        chip_column.setSpacing(4)
        for key in QUICK:
            chip = translated(PushButton(), key)
            chip.setMinimumHeight(30)
            chip.clicked.connect(lambda _=False, value=key: self.ask(tr(value)))
            chip_column.addWidget(chip)
            self.chips.append(chip)
        card.content.addLayout(chip_column)
        row = QHBoxLayout()
        self.input = LineEdit()
        self.input.setMaxLength(500)
        self.input.setPlaceholderText(tr("analyzer.ask_placeholder"))
        self.input.returnPressed.connect(lambda: self.ask(self.input.text()))
        self.input.textChanged.connect(lambda _: self._update_buttons())
        self.send_button = PrimaryPushButton(FluentIcon.SEND, "")
        self.send_button.setToolTip(tr("assistant.send"))
        self.send_button.clicked.connect(lambda: self.ask(self.input.text()))
        row.addWidget(self.input, 1)
        row.addWidget(self.send_button)
        card.content.addLayout(row)
        return card

    def _set_headers(self) -> None:
        for name, table in self.tables.items():
            first = "analyzer.col_type" if name == "types" else "analyzer.col_name"
            third = "analyzer.col_files" if name == "types" else "analyzer.col_share"
            table.setHeaderLabels([tr(first), tr("cleaner.col_size"), tr(third)])

    # -- scanning -------------------------------------------------------------
    def choose_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, tr("analyzer.choose"))
        if folder:
            self.set_target(folder)
            self.start_scan()

    def set_target(self, path: str) -> None:
        index = self.target.findData(path)
        if index < 0:
            self.target.addItem(path, userData=path)
            index = self.target.count() - 1
        self.target.setCurrentIndex(index)

    def start_scan(self) -> None:
        path = self.target.currentData()
        if self._busy or not path:
            return
        self._cancel = threading.Event()
        self._set_busy(True)
        self.status_label.setText(tr("analyzer.scanning", path=path))
        cancel = self._cancel

        def run(progress: Callable[[AnalyzeProgress], None]) -> DiskScan:
            return scan_tree(Path(str(path)), progress=progress, cancel=cancel)

        worker = ProgressWorker(run)
        worker.signals.progress.connect(self._on_progress)
        worker.signals.finished.connect(self._on_scanned)
        worker.signals.failed.connect(self._on_failed)
        QThreadPool.globalInstance().start(worker)

    def _cancel_scan(self) -> None:
        self._cancel.set()

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        for widget in (self.scan_button, self.browse_button, self.target):
            widget.setEnabled(not busy)
        self.cancel_button.setVisible(busy)
        self.progress.setVisible(busy)
        if busy:
            self.progress.start()
        else:
            self.progress.stop()
        self._update_buttons()

    def _on_progress(self, payload: object) -> None:
        if isinstance(payload, AnalyzeProgress) and self._busy:
            self.status_label.setText(
                tr(
                    "analyzer.progress",
                    files=format_count(payload.files),
                    size=format_bytes(payload.bytes),
                )
            )

    def _on_scanned(self, payload: object) -> None:
        self.scan = cast(DiskScan, payload)
        self._set_busy(False)
        self._summary()
        self._fill_global_tables()
        self.open_folder(self.scan.root)
        self._show_item(None)

    def _summary(self) -> None:
        scan = self.scan
        if scan is None:
            self.status_label.setText(tr("analyzer.start_hint"))
            return
        text = tr(
            "analyzer.done",
            size=format_bytes(scan.root.size),
            files=format_count(scan.root.files),
            seconds=f"{scan.seconds:.0f}",
        )
        if scan.denied:
            text += " " + tr("analyzer.denied", count=format_count(scan.denied))
        if scan.cancelled:
            text += " " + tr("analyzer.partial")
        self.status_label.setText(text)

    def _on_failed(self, message: str) -> None:
        self._set_busy(False)
        self.status_label.setText("")
        self.info("error", message)

    # -- browsing -------------------------------------------------------------
    def open_folder(self, node: DiskNode) -> None:
        self.folder = node
        self.path_label.setText(f"{node.path}  —  {format_bytes(node.size)}")
        self.up_button.setEnabled(node.parent is not None)
        self.treemap.set_folder(node)
        self._fill_folder()
        self.show_tab("folder")

    def go_up(self) -> None:
        if self.folder is not None and self.folder.parent is not None:
            self.open_folder(self.folder.parent)

    def show_tab(self, name: str) -> None:
        self.tab = name
        self.tabs.setCurrentItem(name)
        self.stack.setCurrentWidget(self.tables[name])

    def _row(self, node: DiskNode, label: str, third: str) -> QTreeWidgetItem:
        icon = "📁" if node.is_dir else "📄"
        row = QTreeWidgetItem([f"{icon}  {label}", format_bytes(node.size), third])
        row.setData(0, Qt.ItemDataRole.UserRole, node)
        row.setToolTip(0, str(node.path))
        return row

    def _fill_folder(self) -> None:
        table = self.tables["folder"]
        table.clear()
        folder = self.folder
        if folder is None:
            return
        for node in folder.children[:LIST_LIMIT]:
            bar = "▮" * max(1, round(node.share() * 8)) if node.size else ""
            table.addTopLevelItem(self._row(node, node.name, f"{node.share():.0%}  {bar}"))
        if folder.other_files:
            label = tr("analyzer.small_files", count=format_count(folder.other_files))
            table.addTopLevelItem(QTreeWidgetItem([label, format_bytes(folder.other_size), ""]))

    def _fill_global_tables(self) -> None:
        largest, types = self.tables["largest"], self.tables["types"]
        largest.clear()
        types.clear()
        scan = self.scan
        if scan is None:
            return
        total = max(1, scan.root.size)
        for node in scan.largest:
            largest.addTopLevelItem(self._row(node, node.name, f"{node.size / total:.1%}"))
        for suffix, size, count in scan.extensions:
            types.addTopLevelItem(
                QTreeWidgetItem(
                    [
                        suffix or tr("analyzer.no_extension"),
                        format_bytes(size),
                        format_count(count),
                    ]
                )
            )

    def _on_row(self, name: str) -> None:
        rows = self.tables[name].selectedItems()
        node = rows[0].data(0, Qt.ItemDataRole.UserRole) if rows else None
        if node is not None:
            self.select(node)

    def _on_double(self, row: QTreeWidgetItem) -> None:
        node = row.data(0, Qt.ItemDataRole.UserRole)
        if node is not None and node.is_dir:
            # Rebuilding the table inside its own signal is unsafe; defer it.
            QTimer.singleShot(0, self, lambda: self.open_folder(node))

    # -- inspector ------------------------------------------------------------
    def select(self, node: DiskNode) -> None:
        if node is self.current:
            return
        self.treemap.set_current(node)
        self._show_item(node)

    def _show_item(self, node: DiskNode | None) -> None:
        self.current = node
        self.blocked_label.setText("")
        if node is None:
            self.name_label.setText(tr("analyzer.nothing_title"))
            self.meta_label.setText("")
            self.note_label.setText(tr("analyzer.nothing_body"))
            self.badge.setVisible(False)
        else:
            info = self.service.info(node)
            self.name_label.setText(node.name)
            self.meta_label.setText(
                f"{node.path}\n{format_bytes(node.size)}"
                + (
                    f" · {tr('common.files', count=format_count(node.files))}"
                    if node.is_dir
                    else ""
                )
            )
            self.badge.set_risk(info.risk.value)
            self.badge.setVisible(True)
            self.note_label.setText(info.text(self.services.config.ui.language))
        self._render_chat()
        self._update_buttons()

    def _update_buttons(self) -> None:
        node = self.current
        has = node is not None and not self._busy
        self.explorer_button.setEnabled(node is not None)
        self.delete_button.setEnabled(has and node is not None and node.parent is not None)
        fresh = node is not None and not self._histories.get(str(node.path))
        for widget in (self.explorer_button, self.delete_button, self.input, self.send_button):
            widget.setVisible(node is not None)
        for chip in self.chips:
            chip.setEnabled(has and not self._asking)
            chip.setVisible(fresh and not self._asking)
        self.input.setEnabled(node is not None)
        self.send_button.setEnabled(has and not self._asking and bool(self.input.text().strip()))

    def open_current(self) -> None:
        if self.current is not None:
            open_in_explorer(self.current.path)

    # -- removal --------------------------------------------------------------
    def recycle_current(self) -> None:
        node = self.current
        if node is None or self._busy:
            return
        self._set_busy(True)
        worker = Worker(lambda: (node, self.service.check_delete(node)))
        worker.signals.finished.connect(self._on_checked)
        worker.signals.failed.connect(self._on_failed)
        QThreadPool.globalInstance().start(worker)

    def _explain_block(self, reason: str) -> str:
        key = f"analyzer.block_{reason}"
        text = tr(key)
        return tr("analyzer.block_other", reason=reason) if text == key else text

    def _on_checked(self, payload: object) -> None:
        node, check = cast(tuple[DiskNode, DeleteCheck], payload)
        self._set_busy(False)
        if not check.allowed:
            self.blocked_label.setText(self._explain_block(check.reason))
            self.info("warning", self._explain_block(check.reason))
            return
        body = tr("analyzer.confirm_body", path=str(node.path), size=format_bytes(node.size))
        if not MessageBox(tr("analyzer.recycle"), body, self.window()).exec():
            return
        self._set_busy(True)
        worker = Worker(lambda: (node, self.service.recycle(node)))
        worker.signals.finished.connect(self._on_recycled)
        worker.signals.failed.connect(self._on_failed)
        QThreadPool.globalInstance().start(worker)

    def _on_recycled(self, payload: object) -> None:
        node, result = cast(tuple[DiskNode, DeleteCheck], payload)
        self._set_busy(False)
        if not result.allowed:
            self.info("error", self._explain_block(result.reason))
            return
        folder = self.folder
        remove_node(node)
        if folder is not None:
            self.open_folder(folder)
        if self.scan is not None:
            largest = self.tables["largest"]
            for index in range(largest.topLevelItemCount() - 1, -1, -1):
                if largest.topLevelItem(index).data(0, Qt.ItemDataRole.UserRole) is node:
                    largest.takeTopLevelItem(index)
        self._show_item(None)
        self.info("success", tr("analyzer.recycled", size=format_bytes(node.size)))

    # -- chat -----------------------------------------------------------------
    def _history(self) -> list[tuple[str, str]]:
        if self.current is None:
            return []
        return self._histories.setdefault(str(self.current.path), [])

    def _bubble(self, text: str, *, mine: bool, risk: str = "") -> None:
        bubble = Card(padding=10, name="bubbleUser" if mine else "bubbleAi")
        bubble.content.addWidget(Label("assistant.you" if mine else "assistant.ai", "accent"))
        body = Label(role="body", text=text, wrap=True)
        body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        bubble.content.addWidget(body)
        if risk:
            row = QHBoxLayout()
            row.addWidget(RiskBadge(risk))
            row.addStretch(1)
            bubble.content.addLayout(row)
        self._chat.insertWidget(self._chat.count() - 1, bubble)
        QTimer.singleShot(
            40,
            self,
            lambda: self.chat_scroll.verticalScrollBar().setValue(
                self.chat_scroll.verticalScrollBar().maximum()
            ),
        )

    def _render_chat(self) -> None:
        clear_layout(self._chat)
        self._chat.addStretch(1)
        for question, answer in self._history():
            self._bubble(question, mine=True)
            self._bubble(answer, mine=False)

    def ask(self, question: str) -> None:
        node, question = self.current, question.strip()
        if node is None or not question or self._asking:
            return
        advisor = self.services.get_advisor()
        language = self.services.config.ui.language
        facts = self.service.facts(node, language)
        history = list(self._history())
        if self.services.config.llm.always_preview and not advisor.offline:
            prompt = build_explain_prompt(facts, question, history=history, language=language)
            if not confirm_payload(prompt, self.window()):
                return
        self.input.clear()
        self._asking = True
        self._update_buttons()
        self._bubble(question, mine=True)
        worker = Worker(
            lambda: (
                node,
                question,
                advisor.explain(facts, question, history=history, language=language),
            )
        )
        worker.signals.finished.connect(self._on_answer)
        worker.signals.failed.connect(self._on_answer_failed)
        QThreadPool.globalInstance().start(worker)

    def _on_answer(self, payload: object) -> None:
        node, question, answer = cast(tuple[DiskNode, str, FileAnswer], payload)
        self._asking = False
        text = answer.text
        if answer.error:
            text = f"{text}\n\n({tr('errors.llm_failed')})"
        self._histories.setdefault(str(node.path), []).append((question, text))
        if node is self.current:
            # The newest answer is shown with its merged verdict.
            self._bubble(text, mine=False, risk=answer.risk)
        self._update_buttons()

    def _on_answer_failed(self, _message: str) -> None:
        self._asking = False
        self._bubble(tr("assistant.error"), mine=False)
        self._update_buttons()

    def retranslate(self) -> None:
        super().retranslate()
        for name in TABS:
            self.tabs.widget(name).setText(tr(f"analyzer.tab_{name}"))
        self._set_headers()
        self.input.setPlaceholderText(tr("analyzer.ask_placeholder"))
        self._summary()
        self._fill_folder()
        self._show_item(self.current)
