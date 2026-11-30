"""Disk page: where the space went, and a chat about any file or folder."""

from __future__ import annotations

import os
import shutil
import threading
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import cast

import psutil
from PySide6.QtCore import QPoint, QSize, Qt, QThreadPool, QTimer
from PySide6.QtGui import QGuiApplication, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QBoxLayout,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QScrollArea,
    QSplitter,
    QStackedWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    Action,
    ComboBox,
    FluentIcon,
    IndeterminateProgressBar,
    LineEdit,
    MessageBox,
    PrimaryPushButton,
    PrimaryToolButton,
    PushButton,
    RoundMenu,
    SegmentedWidget,
    TransparentPushButton,
    TransparentToolButton,
    TreeWidget,
)
from shiboken6 import isValid

from tidyai.ai.models import Advice
from tidyai.ai.plan import FileAnswer, build_explain_prompt
from tidyai.analyzer import AnalyzerService, DeleteCheck, DiskNode, DiskScan
from tidyai.analyzer.insight import Finding, investigate
from tidyai.analyzer.scan import (
    AnalyzeProgress,
    find_by_name,
    list_small_files,
    remove_node,
    scan_tree,
)
from tidyai.core.container import Services
from tidyai.core.decisions import path_key
from tidyai.core.i18n import tr
from tidyai.core.utils import format_bytes, format_count, open_in_explorer, shorten_path, wrappable
from tidyai.safety import merge_verdict
from tidyai.ui.theme import RISK_COLORS, SPACE_M, SPACE_S
from tidyai.ui.widgets.admin import AdminButton
from tidyai.ui.widgets.cards import (
    Card,
    HeroCard,
    Label,
    RiskBadge,
    clear_layout,
    mark_dangerous,
    translated,
)
from tidyai.ui.widgets.charts import MiniBar
from tidyai.ui.widgets.decision_menu import decision_menu
from tidyai.ui.widgets.disk_list import (
    COLOR_ROLE,
    FRACTION_ROLE,
    Breadcrumbs,
    ShareDelegate,
    kind_icon,
)
from tidyai.ui.widgets.insight_panel import InsightPanel, candidates_for, merge
from tidyai.ui.widgets.page import Page, align_headers
from tidyai.ui.widgets.payload_dialog import confirm_payload
from tidyai.ui.widgets.treemap import (
    OTHER_COLOR,
    TreemapWidget,
    branch_color,
    type_color,
)
from tidyai.ui.widgets.workers import ProgressWorker, Worker

TABS = ("folder", "largest", "types", "insight")
#: Search results have a list of their own but no tab.
TABLES = (*TABS, "search")
#: Letters needed before a search starts.
SEARCH_FROM = 2
QUICK = ("analyzer.q_what", "analyzer.q_delete", "analyzer.q_free")
LIST_LIMIT = 300
#: Names listed in the confirmation and the inspector before "and N more".
NAMES_SHOWN = 8
#: Tables whose rows have a check box.
MARKABLE = ("folder", "largest", "insight", "search")
#: Page width from which the inspector gets more room.
WIDE_PAGE = 1380
MIN_PAGE = 640
#: Below this height the extras make room for the list and the map.
SHORT_PAGE = 720
#: Columns of the folder tree.  The last two hide when the list gets narrow.
FILES_COLUMN, DATE_COLUMN = 3, 4
NARROW_LIST = 760
_PLACEHOLDER_ROLE = Qt.ItemDataRole.UserRole + 7
#: The folder whose small files a row stands for.
_SMALL_ROLE = Qt.ItemDataRole.UserRole + 8


def quick_places() -> list[tuple[str, str]]:
    """``(text key, path)`` of the places people usually want to look at."""
    home = Path.home()
    drive = os.environ.get("SYSTEMDRIVE", "C:") + os.sep
    places = (
        ("analyzer.place_downloads", home / "Downloads"),
        ("analyzer.place_desktop", home / "Desktop"),
        ("analyzer.place_system", Path(drive)),
    )
    return [(key, str(path)) for key, path in places if path.is_dir()]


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
        #: Filled only while several items are selected at once.
        self.chosen: list[DiskNode] = []
        #: Ticked check boxes.  They stay while folders are opened and closed.
        self.marked: dict[int, DiskNode] = {}
        self.tab = "folder"
        self._busy = False
        self._asking = False
        self._analysing = False
        self._tall_list = False
        self._short = False
        self._cancel = threading.Event()
        self._histories: dict[str, list[tuple[str, str]]] = {}
        self._build_ui()
        # Without this the side-by-side layout would stop the window shrinking
        # far enough to switch back to the stacked one.
        self.setMinimumWidth(MIN_PAGE)
        self._show_item(None)

    # -- UI -----------------------------------------------------------------
    def _build_ui(self) -> None:
        self.admin = AdminButton(self.services)
        self.add_header_action(self.admin)
        self.body.setSpacing(SPACE_M)
        self.body.addWidget(self._build_toolbar())

        columns = QHBoxLayout()
        columns.setSpacing(SPACE_M)
        columns.addWidget(self._build_browser(), 1)
        columns.addWidget(self._build_inspector(), 0)
        self.body.addLayout(columns, 1)

    def _build_toolbar(self) -> Card:
        """Where to look, and how full that drive is."""
        card = HeroCard(padding=14)
        toolbar = QHBoxLayout()
        toolbar.setSpacing(SPACE_S)
        self.target = ComboBox()
        self.target.setMinimumWidth(150)
        self.target.setMaximumWidth(300)
        self._targets_loaded = False
        self.target.currentIndexChanged.connect(lambda _: self._show_capacity())
        toolbar.addWidget(self.target)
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
        toolbar.addSpacing(SPACE_M)

        capacity = QVBoxLayout()
        capacity.setSpacing(5)
        self.capacity_label = Label(role="strong", wrap=True)
        self.capacity_bar = MiniBar(height=8)
        capacity.addWidget(self.capacity_label)
        capacity.addWidget(self.capacity_bar)
        toolbar.addLayout(capacity, 1)
        card.content.addLayout(toolbar)
        self.places_row = QWidget()
        self.places_row.setObjectName("transparent")
        places = QHBoxLayout(self.places_row)
        places.setContentsMargins(0, 0, 0, 0)
        places.setSpacing(SPACE_S)
        places.addWidget(Label("analyzer.places", "caption"))
        self.place_buttons: list[PushButton] = []
        for key, path in quick_places():
            button = translated(PushButton(FluentIcon.FOLDER, ""), key)
            button.clicked.connect(lambda _=False, value=path: self.scan_place(value))
            places.addWidget(button)
            self.place_buttons.append(button)
        places.addStretch(1)
        card.content.addWidget(self.places_row)
        self.status_label = Label(role="caption", text=tr("analyzer.start_hint"), wrap=True)
        card.content.addWidget(self.status_label)
        self.progress = IndeterminateProgressBar(start=False)
        self.progress.setVisible(False)
        card.content.addWidget(self.progress)
        return card

    def on_shown(self) -> None:
        self._load_targets()

    def showEvent(self, event: object) -> None:
        super().showEvent(event)  # type: ignore[arg-type]
        self._load_targets()

    def _load_targets(self) -> None:
        """Drives are listed on first use: asking them can wake a sleeping disk."""
        if self._targets_loaded:
            return
        self._targets_loaded = True
        chosen = self.target.currentData()
        for path in default_targets():
            if self.target.findData(path) < 0:
                self.target.addItem(path, userData=path)
        if chosen:
            self.target.setCurrentIndex(self.target.findData(chosen))
        self._show_capacity()

    def _show_capacity(self) -> None:
        path = self.target.currentData()
        try:
            usage = shutil.disk_usage(str(path)) if path else None
        except OSError:
            usage = None
        if usage is None or not usage.total:
            self.capacity_label.setText("")
            self.capacity_bar.setVisible(False)
            return
        used = (usage.total - usage.free) / usage.total
        self.capacity_label.setText(
            tr(
                "analyzer.capacity",
                drive=Path(str(path)).anchor,
                used=format_bytes(usage.total - usage.free),
                total=format_bytes(usage.total),
                free=format_bytes(usage.free),
            )
        )
        fill = None
        if used > 0.9:
            fill = RISK_COLORS["keep"]
        elif used > 0.8:
            fill = RISK_COLORS["review"]
        self.capacity_bar.setVisible(True)
        self.capacity_bar.set_fraction(used, fill)

    def _build_browser(self) -> QWidget:
        # As in WinDirStat: the tree on top, the map of the same folder below.
        self.browser = QSplitter(Qt.Orientation.Vertical)
        self.browser.setChildrenCollapsible(False)
        self.browser.setHandleWidth(SPACE_M)

        map_card = Card(padding=12)
        path_row = QHBoxLayout()
        self.up_button = TransparentToolButton(FluentIcon.UP)
        self.up_button.setToolTip(tr("analyzer.up"))
        self.up_button.setEnabled(False)
        self.up_button.clicked.connect(self.go_up)
        path_row.addWidget(self.up_button)
        self.crumbs = Breadcrumbs()
        self.crumbs.chosen.connect(self._open_later)
        path_row.addWidget(self.crumbs, 1)
        map_card.content.addLayout(path_row)
        self.treemap = TreemapWidget()
        self.treemap.setMinimumHeight(120)
        self.treemap.selected.connect(self._on_map_selected)
        self.treemap.opened.connect(self.open_folder)
        self.treemap.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.treemap.customContextMenuRequested.connect(self._show_map_menu)
        self._delete_shortcut(self.treemap)
        map_card.content.addWidget(self.treemap, 1)
        self.map_hint = Label("analyzer.map_hint", "caption", wrap=True)
        map_card.content.addWidget(self.map_hint)

        list_card = Card(padding=12)
        self.tabs = SegmentedWidget()
        for name in TABS:
            self.tabs.addItem(
                routeKey=name,
                text=tr(f"analyzer.tab_{name}"),
                onClick=lambda _=False, value=name: self.show_tab(value),
            )
        self.tabs.setCurrentItem(self.tab)
        tab_row = QHBoxLayout()
        tab_row.addWidget(self.tabs)
        tab_row.addStretch(1)
        self.search = LineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumWidth(110)
        self.search.setMaximumWidth(260)
        self.search.setPlaceholderText(tr("analyzer.search"))
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(300)
        self._search_timer.timeout.connect(self.run_search)
        self.search.textChanged.connect(lambda _: self._search_timer.start())
        tab_row.addWidget(self.search, 1)
        list_card.content.addLayout(tab_row)
        self.stack = QStackedWidget()
        self.stack.setMinimumHeight(90)
        self.tables: dict[str, TreeWidget] = {}
        for name in TABLES:
            table = TreeWidget()
            folders = name == "folder"
            table.setRootIsDecorated(folders)
            table.setColumnCount(5 if folders else 4 if name == "insight" else 3)
            table.setIconSize(QSize(20, 20))
            table.setUniformRowHeights(True)
            table.setTextElideMode(Qt.TextElideMode.ElideMiddle)
            table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            view = table.header()
            view.setStretchLastSection(False)
            view.setMinimumSectionSize(60)
            view.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
            for column in range(1, table.columnCount()):
                view.setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed)
            table.setColumnWidth(1, 100)
            table.setColumnWidth(2, 150)
            if folders:
                table.setColumnWidth(FILES_COLUMN, 90)
                table.setColumnWidth(DATE_COLUMN, 100)
                table.itemExpanded.connect(self._populate)
            if name == "insight":
                view.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
                table.setColumnWidth(2, 130)
            elif name != "types":
                table.setItemDelegateForColumn(2, ShareDelegate(table))
            self._delete_shortcut(table)
            if name != "types":
                # Ctrl and Shift select several items, as in Explorer.
                table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
            table.itemSelectionChanged.connect(lambda value=name: self._on_row(value))
            table.itemChanged.connect(self._on_mark)
            table.itemDoubleClicked.connect(lambda row, _column: self._on_double(row))
            table.itemActivated.connect(lambda row, _column: self._on_double(row))
            table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            table.customContextMenuRequested.connect(
                lambda point, value=table: self._show_menu(value, point)
            )
            up = QShortcut(QKeySequence(Qt.Key.Key_Backspace), table)
            up.setContext(Qt.ShortcutContext.WidgetShortcut)
            up.activated.connect(self._go_up_later)
            self.tables[name] = table
            if name == "insight":
                self.insight = InsightPanel(table)
                self.insight.analyze_requested.connect(self.analyze_folder)
                self.insight.select_safe_requested.connect(self.select_safe)
                self.stack.addWidget(self.insight)
            else:
                self.stack.addWidget(table)
        list_card.content.addWidget(self.stack, 1)
        list_card.content.addWidget(self._build_mark_bar())
        self.browser.addWidget(list_card)
        self.browser.addWidget(map_card)
        self.map_card = map_card
        self.browser.setStretchFactor(0, 1)
        self.browser.setStretchFactor(1, 1)
        self.browser.setSizes([450, 450])
        self._set_headers()
        return self.browser

    def _build_mark_bar(self) -> QWidget:
        """Appears under the list while something is ticked."""
        self.mark_bar = QWidget()
        self.mark_bar.setObjectName("transparent")
        # One line in a wide window, two when the buttons would be cut off.
        self._mark_layout = QBoxLayout(QBoxLayout.Direction.LeftToRight, self.mark_bar)
        self._mark_layout.setContentsMargins(0, 0, 0, 0)
        self._mark_layout.setSpacing(SPACE_S)
        summary, row = QHBoxLayout(), QHBoxLayout()
        row.setSpacing(SPACE_S)
        self.mark_label = Label(role="strong", wrap=True)
        summary.addWidget(self.mark_label, 1)
        self.unmark_button = translated(TransparentPushButton(""), "analyzer.unmark")
        self.unmark_button.clicked.connect(self.clear_marks)
        summary.addWidget(self.unmark_button)
        self.mark_recycle_button = translated(
            PrimaryPushButton(FluentIcon.DELETE, ""), "analyzer.recycle"
        )
        self.mark_recycle_button.clicked.connect(self.recycle_marked)
        row.addWidget(self.mark_recycle_button)
        self.mark_forever_button = mark_dangerous(
            translated(PushButton(""), "analyzer.delete_forever")
        )
        self.mark_forever_button.clicked.connect(self.delete_marked_forever)
        row.addWidget(self.mark_forever_button)
        self._mark_layout.addLayout(summary, 1)
        self._mark_layout.addLayout(row)
        self.mark_bar.setVisible(False)
        return self.mark_bar

    def _delete_shortcut(self, widget: QWidget) -> None:
        """The keys act on the ticked items, or on the selection if none are."""
        shortcut = QShortcut(QKeySequence(Qt.Key.Key_Delete), widget)
        shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
        shortcut.activated.connect(self.recycle_marked)
        forever = QShortcut(QKeySequence("Shift+Delete"), widget)
        forever.setContext(Qt.ShortcutContext.WidgetShortcut)
        forever.activated.connect(self.delete_marked_forever)

    def resizeEvent(self, event: object) -> None:
        super().resizeEvent(event)  # type: ignore[arg-type]
        wide = self.width() >= WIDE_PAGE
        self.inspector.setFixedWidth(370 if wide else 310)
        self._short = self.height() < SHORT_PAGE
        self.places_row.setVisible(not self._short)
        self.map_hint.setVisible(not self._short)
        self.treemap.setMinimumHeight(60 if self._short else 120)
        self._fit_map()
        self._fit_columns()

    def _fit_map(self) -> None:
        """In a short window the bar of ticked items takes the place of the map."""
        self.map_card.setVisible(not (self._short and self.marked))

    def _fit_columns(self) -> None:
        narrow = self.width() - self.inspector.width() < NARROW_LIST
        table = self.tables["folder"]
        table.setColumnHidden(FILES_COLUMN, narrow)
        table.setColumnHidden(DATE_COLUMN, narrow)
        direction = QBoxLayout.Direction
        self._mark_layout.setDirection(direction.TopToBottom if narrow else direction.LeftToRight)

    def _build_inspector(self) -> Card:
        card = Card(padding=18)
        self.inspector = card
        card.setFixedWidth(330)
        scroll = QScrollArea()
        scroll.setObjectName("pageScroll")
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.viewport().setAutoFillBackground(False)
        holder = QWidget()
        holder.setObjectName("transparent")
        body = QVBoxLayout(holder)
        body.setContentsMargins(0, 0, 4, 0)
        body.setSpacing(SPACE_S)
        head = QHBoxLayout()
        head.setSpacing(12)
        self.item_icon = QLabel()
        self.item_icon.setFixedSize(40, 40)
        self.item_icon.setScaledContents(True)
        head.addWidget(self.item_icon, 0, Qt.AlignmentFlag.AlignTop)
        titles = QVBoxLayout()
        titles.setSpacing(1)
        self.name_label = Label(role="heading", wrap=True)
        self.size_label = Label(role="metric")
        titles.addWidget(self.name_label)
        titles.addWidget(self.size_label)
        head.addLayout(titles, 1)
        card.content.addLayout(head)
        self.meta_label = Label(role="caption", wrap=True)
        body.addWidget(self.meta_label)

        self.verdict_box = Card(padding=12, name="inset")
        badge_row = QHBoxLayout()
        self.badge = RiskBadge("review")
        badge_row.addWidget(self.badge)
        badge_row.addStretch(1)
        self.verdict_box.content.addLayout(badge_row)
        self.note_label = Label(role="muted", wrap=True)
        self.verdict_box.content.addWidget(self.note_label)
        body.addWidget(self.verdict_box)
        self.insight_button = translated(PushButton(FluentIcon.ROBOT, ""), "analyzer.insight_here")
        self.insight_button.clicked.connect(self.analyze_folder)
        body.addWidget(self.insight_button)
        buttons = QVBoxLayout()
        buttons.setSpacing(SPACE_S)
        self.explorer_button = translated(
            PushButton(FluentIcon.FOLDER, ""), "common.open_in_explorer"
        )
        self.explorer_button.clicked.connect(self.open_current)
        body.addWidget(self.explorer_button)
        self.delete_button = translated(
            PrimaryPushButton(FluentIcon.DELETE, ""), "analyzer.recycle"
        )
        self.delete_button.clicked.connect(self.recycle_current)
        self.forever_button = mark_dangerous(translated(PushButton(""), "analyzer.delete_forever"))
        self.forever_button.setToolTip(tr("analyzer.delete_forever_hint"))
        self.forever_button.clicked.connect(self.delete_current_forever)
        self.blocked_label = Label(role="caption", wrap=True)
        buttons.addWidget(self.delete_button)
        buttons.addWidget(self.forever_button)
        buttons.addWidget(self.blocked_label)
        card.content.addLayout(buttons)

        self._chat = QVBoxLayout()
        self._chat.setSpacing(SPACE_S)
        self._chat.addStretch(1)
        body.addLayout(self._chat, 1)
        self.chips: list[PushButton] = []
        chip_column = QVBoxLayout()
        chip_column.setSpacing(5)
        for key in QUICK:
            chip = translated(PushButton(FluentIcon.CHAT, ""), key)
            chip.setMinimumHeight(30)
            chip.clicked.connect(lambda _=False, value=key: self.ask(tr(value)))
            chip_column.addWidget(chip)
            self.chips.append(chip)
        body.addLayout(chip_column)
        scroll.setWidget(holder)
        holder.setAutoFillBackground(False)
        self.chat_scroll = scroll
        card.content.addWidget(scroll, 1)
        row = QHBoxLayout()
        self.input = LineEdit()
        self.input.setMaxLength(500)
        self.input.setMinimumHeight(36)
        self.input.setPlaceholderText(tr("analyzer.ask_placeholder"))
        self.input.returnPressed.connect(lambda: self.ask(self.input.text()))
        self.input.textChanged.connect(lambda _: self._update_buttons())
        self.send_button = PrimaryToolButton(FluentIcon.SEND)
        self.send_button.setFixedSize(40, 36)
        self.send_button.setToolTip(tr("assistant.send"))
        self.send_button.clicked.connect(lambda: self.ask(self.input.text()))
        row.addWidget(self.input, 1)
        row.addWidget(self.send_button)
        card.content.addLayout(row)
        return card

    def _set_headers(self) -> None:
        for name, table in self.tables.items():
            if name == "insight":
                table.setHeaderLabels(
                    [
                        tr("analyzer.col_name"),
                        tr("cleaner.col_size"),
                        tr("analyzer.col_verdict"),
                        tr("analyzer.col_why"),
                    ]
                )
                align_headers(table)
                continue
            first = "analyzer.col_type" if name == "types" else "analyzer.col_name"
            third = "analyzer.col_files" if name == "types" else "analyzer.col_share"
            titles = [tr(first), tr("cleaner.col_size"), tr(third)]
            if name == "folder":
                titles += [tr("analyzer.col_files"), tr("analyzer.col_modified")]
            table.setHeaderLabels(titles)
            header = table.headerItem()
            left = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
            for column in (0, 2, FILES_COLUMN, DATE_COLUMN):
                if column < table.columnCount():
                    header.setTextAlignment(column, left)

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
        self.search.clear()
        self.status_label.setText(tr("analyzer.scanning", path=path))
        cancel = self._cancel

        def run(progress: Callable[[AnalyzeProgress], None]) -> DiskScan:
            return scan_tree(Path(str(path)), progress=progress, cancel=cancel)

        worker = ProgressWorker(run)
        worker.signals.progress.connect(self._on_progress)
        worker.signals.finished.connect(self._on_scanned)
        worker.signals.failed.connect(self._on_failed)
        QThreadPool.globalInstance().start(worker)

    def scan_place(self, path: str) -> None:
        if not self._busy:
            self.set_target(path)
            self.start_scan()

    # -- search ---------------------------------------------------------------
    def run_search(self) -> None:
        self._search_timer.stop()
        text, scan = self.search.text().strip(), self.scan
        if scan is None or len(text) < SEARCH_FROM:
            if self.tab == "search":
                self.show_tab("folder")
            return

        def find() -> object:
            return scan, text, find_by_name(scan.root, text)

        worker = Worker(find)
        worker.signals.finished.connect(self._on_search)
        worker.signals.failed.connect(self._on_failed)
        QThreadPool.globalInstance().start(worker)

    def _on_search(self, payload: object) -> None:
        scan, text, found = cast(tuple[DiskScan, str, list[DiskNode]], payload)
        # Typing went on or a new scan started: this answer is out of date.
        if scan is not self.scan or text != self.search.text().strip():
            return
        table = self.tables["search"]
        table.clear()
        total = max(1, scan.root.size)
        for node in found:
            if not self._attached(node):
                continue
            fill = type_color(node.extension) if not node.is_dir else OTHER_COLOR
            table.addTopLevelItem(self._row(node, node.size / total, fill))
        if not table.topLevelItemCount():
            table.addTopLevelItem(QTreeWidgetItem([tr("analyzer.search_none"), "", ""]))
        self.show_tab("search")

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
        self._show_capacity()
        self._summary()
        self.insight.clear()
        self.clear_marks()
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
        if scan.denied and not self.admin.elevated:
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
        self.up_button.setEnabled(node.parent is not None)
        self.treemap.set_folder(node)
        self.crumbs.set_node(node, format_bytes(node.size))
        self._fill_folder()
        self.show_tab("folder")

    def _open_later(self, node: DiskNode) -> None:
        # The clicked breadcrumb is destroyed while rebuilding; defer it.
        QTimer.singleShot(0, self, lambda: self.open_folder(node))

    def go_up(self) -> None:
        if self.folder is not None and self.folder.parent is not None:
            self.open_folder(self.folder.parent)

    def show_tab(self, name: str) -> None:
        self.tab = name
        if name != "search":
            self.tabs.setCurrentItem(name)
        # The analysis is read, not looked up on the map: give it the room.
        if (name == "insight") != self._tall_list:
            self._tall_list = name == "insight"
            total = sum(self.browser.sizes())
            share = 0.75 if self._tall_list else 0.5
            self.browser.setSizes([int(total * share), total - int(total * share)])
        self.stack.setCurrentWidget(self.insight if name == "insight" else self.tables[name])

    def _row(self, node: DiskNode, fraction: float, fill: str) -> QTreeWidgetItem:
        glyph = FluentIcon.FOLDER if node.is_dir else FluentIcon.DOCUMENT
        row = QTreeWidgetItem([node.name, format_bytes(node.size), ""])
        row.setIcon(0, kind_icon(glyph, fill))
        row.setData(0, Qt.ItemDataRole.UserRole, node)
        row.setData(2, FRACTION_ROLE, fraction)
        row.setData(2, COLOR_ROLE, fill)
        row.setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row.setToolTip(0, str(node.path))
        row.setCheckState(0, self._mark_state(node))
        return row

    def _fill_folder(self) -> None:
        table = self.tables["folder"]
        table.clear()
        if self.folder is not None:
            self._add_rows(table.invisibleRootItem(), self.folder)

    def _add_rows(self, parent: QTreeWidgetItem, folder: DiskNode) -> None:
        # Same order as the map, so row colours match the blocks.
        for index, node in enumerate(folder.children[:LIST_LIMIT]):
            fill = branch_color(index) if folder is self.folder else self.treemap.color_of(node)
            row = self._row(node, node.share(), fill)
            row.setText(FILES_COLUMN, format_count(node.files) if node.is_dir else "")
            if node.modified:
                row.setText(DATE_COLUMN, f"{datetime.fromtimestamp(node.modified):%d.%m.%Y}")
            if node.is_dir and (node.children or node.other_files):
                # Rows are created only when a folder is opened.
                placeholder = QTreeWidgetItem([""])
                placeholder.setData(0, _PLACEHOLDER_ROLE, True)
                row.addChild(placeholder)
            parent.addChild(row)
        if folder.other_files:
            label = tr("analyzer.small_files", count=format_count(folder.other_files))
            row = QTreeWidgetItem([label, format_bytes(folder.other_size), ""])
            row.setData(2, FRACTION_ROLE, folder.other_size / max(1, folder.size))
            row.setData(2, COLOR_ROLE, OTHER_COLOR)
            row.setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            # Opening the row lists the files one by one.
            row.setData(0, _SMALL_ROLE, folder)
            placeholder = QTreeWidgetItem([""])
            placeholder.setData(0, _PLACEHOLDER_ROLE, True)
            row.addChild(placeholder)
            parent.addChild(row)

    def _show_small_files(self, row: QTreeWidgetItem) -> None:
        """Replace the "small files" row with the files themselves."""
        table = self.tables["folder"]
        # A new scan may have destroyed the row while the call was waiting.
        if not isValid(row) or row.treeWidget() is not table:
            return
        folder = row.data(0, _SMALL_ROLE)
        parent = row.parent() or table.invisibleRootItem()
        added = list_small_files(folder)
        if not added:
            row.setExpanded(False)
            return
        parent.removeChild(row)
        # Rebuild this level so that the new files sit in order of size.
        opened = {
            id(child.data(0, Qt.ItemDataRole.UserRole))
            for child in (parent.child(i) for i in range(parent.childCount()))
            if child.isExpanded()
        }
        position = table.verticalScrollBar().value()
        table.blockSignals(True)
        parent.takeChildren()
        table.blockSignals(False)
        self._add_rows(parent, folder)
        for index in range(parent.childCount()):
            child = parent.child(index)
            if id(child.data(0, Qt.ItemDataRole.UserRole)) in opened:
                self._populate(child)
                child.setExpanded(True)
        table.verticalScrollBar().setValue(position)
        if folder is self.folder:
            self.treemap.set_folder(folder)

    def _populate(self, row: QTreeWidgetItem) -> None:
        if row.data(0, _SMALL_ROLE) is not None:
            # The row removes itself, which is unsafe inside its own signal.
            QTimer.singleShot(0, self, lambda: self._show_small_files(row))
            return
        if row.childCount() == 1 and row.child(0).data(0, _PLACEHOLDER_ROLE):
            node = row.data(0, Qt.ItemDataRole.UserRole)
            row.takeChild(0)
            self._add_rows(row, node)

    def reveal(self, node: DiskNode) -> None:
        """Open the tree down to ``node`` and put the cursor on it."""
        chain: list[DiskNode] = []
        step: DiskNode | None = node
        while step is not None and step is not self.folder:
            chain.append(step)
            step = step.parent
        if step is None:
            return
        table = self.tables["folder"]
        row = table.invisibleRootItem()
        found: QTreeWidgetItem | None = None
        for wanted in reversed(chain):
            if found is not None:
                self._populate(found)
                found.setExpanded(True)
                row = found
            match = next(
                (
                    row.child(index)
                    for index in range(row.childCount())
                    if row.child(index).data(0, Qt.ItemDataRole.UserRole) is wanted
                ),
                None,
            )
            if match is None:
                break
            found = match
        if found is None:
            return
        if found.isSelected():
            table.scrollToItem(found)
            return
        table.blockSignals(True)
        table.setCurrentItem(found)
        table.blockSignals(False)
        table.scrollToItem(found)
        table.viewport().update()

    def _on_map_selected(self, node: DiskNode) -> None:
        self.show_tab("folder")
        self.select(node)
        self.reveal(node)

    def _show_map_menu(self, point: QPoint) -> None:
        node = self.treemap.tile_at(point.x(), point.y())
        if node is not None:
            self.reveal(node)
            self.item_menu(node).exec(self.treemap.mapToGlobal(point))

    def _fill_global_tables(self) -> None:
        largest, types = self.tables["largest"], self.tables["types"]
        largest.clear()
        types.clear()
        scan = self.scan
        if scan is None:
            return
        total = max(1, scan.root.size)
        for node in scan.largest:
            largest.addTopLevelItem(self._row(node, node.size / total, type_color(node.extension)))
        for suffix, size, count in scan.extensions:
            row = QTreeWidgetItem(
                [suffix or tr("analyzer.no_extension"), format_bytes(size), format_count(count)]
            )
            row.setIcon(0, kind_icon(FluentIcon.DOCUMENT, type_color(suffix)))
            row.setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            types.addTopLevelItem(row)

    def _on_row(self, name: str) -> None:
        nodes = [
            node
            for row in self.tables[name].selectedItems()
            if (node := row.data(0, Qt.ItemDataRole.UserRole)) is not None
        ]
        if len(nodes) > 1:
            self.select_many(nodes)
        elif nodes:
            self.select(nodes[0])

    def _on_double(self, row: QTreeWidgetItem) -> None:
        node = row.data(0, Qt.ItemDataRole.UserRole)
        if node is None or not node.is_dir:
            return
        if row.treeWidget() is self.tables["folder"]:
            return  # the tree opens the folder in place by itself
        # Rebuilding the table inside its own signal is unsafe; defer it.
        QTimer.singleShot(0, self, lambda: self.open_folder(node))

    def _go_up_later(self) -> None:
        QTimer.singleShot(0, self, self.go_up)

    def item_menu(self, node: DiskNode) -> RoundMenu:
        """Everything that can be done with one file or folder."""
        menu = RoundMenu(parent=self)
        self.select(node)
        if node.is_dir:
            menu.addAction(
                Action(
                    FluentIcon.FOLDER,
                    tr("analyzer.menu_open"),
                    triggered=lambda: self._open_later(node),
                )
            )
        menu.addAction(
            Action(
                FluentIcon.LINK,
                tr("common.open_in_explorer"),
                triggered=self.open_current,
            )
        )
        menu.addAction(
            Action(
                FluentIcon.COPY,
                tr("analyzer.menu_copy"),
                triggered=lambda: QGuiApplication.clipboard().setText(str(node.path)),
            )
        )
        menu.addSeparator()
        menu.addAction(
            Action(
                FluentIcon.ROBOT,
                tr("analyzer.q_delete"),
                triggered=lambda: self.ask(tr("analyzer.q_delete")),
            )
        )
        menu.addAction(
            Action(FluentIcon.DELETE, tr("analyzer.recycle"), triggered=self.recycle_current)
        )
        menu.addAction(
            Action(
                FluentIcon.CLOSE,
                tr("analyzer.delete_forever"),
                triggered=self.delete_current_forever,
            )
        )
        menu.addMenu(decision_menu(menu, lambda verdict: self.decide([node], verdict)))
        return menu

    def decide(self, nodes: list[DiskNode], verdict: str | None) -> None:
        """Store (or forget) what the user thinks about these items."""
        for node in nodes:
            if verdict is None:
                self.services.db.remove_decision(str(node.path))
            else:
                self.services.db.set_decision(
                    str(node.path),
                    verdict,
                    size_bytes=node.size,
                    rule_risk=self.service.info(node).risk.value,
                )
        if self.current is not None:
            self._show_item(self.current)
        self.info("success", tr("decision.saved" if verdict else "decision.forgotten"))

    def selection_menu(self, *, marked: bool = False) -> RoundMenu:
        """What can be done with several selected or ticked items together."""
        menu = RoundMenu(parent=self)
        recycle = self.recycle_marked if marked else self.recycle_current
        forever = self.delete_marked_forever if marked else self.delete_current_forever
        menu.addAction(Action(FluentIcon.DELETE, tr("analyzer.recycle"), triggered=recycle))
        menu.addAction(Action(FluentIcon.CLOSE, tr("analyzer.delete_forever"), triggered=forever))
        nodes = list(self.marked.values()) if marked else list(self.chosen)
        menu.addMenu(decision_menu(menu, lambda verdict: self.decide(nodes, verdict)))
        return menu

    def _show_menu(self, table: TreeWidget, point: QPoint) -> None:
        row = table.itemAt(point)
        node = row.data(0, Qt.ItemDataRole.UserRole) if row is not None else None
        if node is None:
            return
        if id(node) in self.marked and len(self.marked) > 1:
            menu = self.selection_menu(marked=True)
        elif node in self.chosen:
            menu = self.selection_menu()
        else:
            menu = self.item_menu(node)
        menu.exec(table.viewport().mapToGlobal(point))

    # -- inspector ------------------------------------------------------------
    def targets(self) -> list[DiskNode]:
        """What the inspector's buttons act on."""
        return self._outermost(self.chosen or ([self.current] if self.current else []))

    @staticmethod
    def _outermost(picked: list[DiskNode]) -> list[DiskNode]:
        """A folder covers anything inside it; the scanned root is never included."""
        marked = {id(node) for node in picked}
        outer: list[DiskNode] = []
        for node in picked:
            parent = node.parent
            while parent is not None and id(parent) not in marked:
                parent = parent.parent
            if parent is None and node.parent is not None:
                outer.append(node)
        return outer

    # -- check boxes ------------------------------------------------------------
    def _mark_state(self, node: DiskNode) -> Qt.CheckState:
        return Qt.CheckState.Checked if id(node) in self.marked else Qt.CheckState.Unchecked

    def _on_mark(self, row: QTreeWidgetItem, column: int) -> None:
        node = row.data(0, Qt.ItemDataRole.UserRole)
        if column != 0 or node is None:
            return
        ticked = row.checkState(0) == Qt.CheckState.Checked
        if ticked == (id(node) in self.marked):
            return  # some other property of the row changed
        if ticked:
            self.marked[id(node)] = node
        else:
            del self.marked[id(node)]
        self._sync_marks()

    def clear_marks(self) -> None:
        self.marked.clear()
        self._sync_marks()

    def _sync_marks(self) -> None:
        """The same item looks the same in every tab; the bar shows the total."""
        for name in MARKABLE:
            table = self.tables[name]
            table.blockSignals(True)
            for row in self._rows(table):
                node = row.data(0, Qt.ItemDataRole.UserRole)
                if node is not None:
                    row.setCheckState(0, self._mark_state(node))
            table.blockSignals(False)
            table.viewport().update()
        targets = self._outermost(list(self.marked.values()))
        self.mark_bar.setVisible(bool(self.marked))
        self._fit_map()
        self.mark_label.setText(
            tr(
                "analyzer.marked",
                count=len(self.marked),
                size=format_bytes(sum(node.size for node in targets)),
            )
        )
        self.mark_label.setToolTip(self._names(targets))

    def select_many(self, nodes: list[DiskNode]) -> None:
        self.current = None
        self.chosen = nodes
        self.treemap.set_current(None)
        self._show_selection()

    def _show_selection(self) -> None:
        targets = self.targets()
        self.blocked_label.setText("")
        self.item_icon.setVisible(False)
        self.verdict_box.setVisible(False)
        self.size_label.setVisible(True)
        self.name_label.setText(tr("analyzer.selected", count=len(self.chosen)))
        self.size_label.setText(format_bytes(sum(node.size for node in targets)))
        self.meta_label.setText(wrappable(self._names(targets)))
        self.meta_label.setToolTip("")
        clear_layout(self._chat)
        self._chat.addStretch(1)
        self._update_buttons()

    @staticmethod
    def _names(nodes: list[DiskNode]) -> str:
        lines = [f"• {node.name} — {format_bytes(node.size)}" for node in nodes[:NAMES_SHOWN]]
        if len(nodes) > NAMES_SHOWN:
            lines.append(tr("analyzer.and_more", count=len(nodes) - NAMES_SHOWN))
        return "\n".join(lines)

    def select(self, node: DiskNode) -> None:
        if node is self.current:
            return
        self.treemap.set_current(node)
        self._show_item(node)
        self.chat_scroll.verticalScrollBar().setValue(0)

    def _show_item(self, node: DiskNode | None) -> None:
        self.chosen = []
        self.current = node
        self.blocked_label.setText("")
        self.item_icon.setVisible(node is not None)
        self.size_label.setVisible(node is not None)
        self.verdict_box.setVisible(node is not None)
        if node is None:
            self.name_label.setText(tr("analyzer.nothing_title"))
            self.meta_label.setText(tr("analyzer.nothing_body"))
            self.meta_label.setToolTip("")
        else:
            info = self.service.info(node)
            glyph = FluentIcon.FOLDER if node.is_dir else FluentIcon.DOCUMENT
            fill = self.treemap.color_of(node)
            if fill == OTHER_COLOR and not node.is_dir:
                fill = type_color(node.extension)
            self.item_icon.setPixmap(kind_icon(glyph, fill).pixmap(40, 40))
            self.name_label.setText(wrappable(node.name))
            self.name_label.setToolTip(node.name)
            self.size_label.setText(format_bytes(node.size))
            details = [shorten_path(node.path, parts=4)]
            if node.parent is not None:
                share = tr("analyzer.share_of", percent=f"{node.share():.0%}")
                if node.is_dir:
                    share += " · " + tr("common.files", count=format_count(node.files))
                details.append(share)
            self.meta_label.setText(wrappable("\n".join(details)))
            self.meta_label.setToolTip(str(node.path))
            level, notes = info.risk, [info.text(self.services.config.ui.language)]
            if (opinion := self.services.model_opinion(node.path, node.size)) is not None:
                level = merge_verdict(level, opinion[0])
                verdict = tr(f"risk.{opinion[0].value}")
                notes.append(tr("ml.says", verdict=verdict, percent=f"{opinion[1]:.0%}"))
            mine = next(
                (
                    d.verdict
                    for d in self.services.db.list_decisions()
                    if path_key(d.path) == path_key(node.path)
                ),
                None,
            )
            if self.services.db.kept_paths().protects(node.path):
                mine = "keep"
            if mine is not None:
                level = merge_verdict(level, mine)
                notes.append(tr("decision.yours", verdict=tr(f"risk.{mine}")))
            self.badge.set_risk(level.value)
            self.note_label.setText(wrappable("\n".join(notes)))
        self._render_chat()
        self._update_buttons()

    def _update_buttons(self) -> None:
        node = self.current
        has = node is not None and not self._busy
        self.explorer_button.setEnabled(node is not None)
        removable = not self._busy and bool(self.targets())
        for widget in (self.mark_recycle_button, self.mark_forever_button):
            widget.setEnabled(not self._busy)
        self.delete_button.setEnabled(removable)
        fresh = node is not None and not self._histories.get(str(node.path))
        self.forever_button.setEnabled(removable)
        self.insight_button.setVisible(node is not None and node.is_dir)
        self.insight_button.setEnabled(not self._busy and not self._analysing)
        for widget in (self.explorer_button, self.input, self.send_button):
            widget.setVisible(node is not None)
        for widget in (self.delete_button, self.forever_button):
            widget.setVisible(node is not None or bool(self.chosen))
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
        self._start_removal(self.targets(), permanent=False)

    def delete_current_forever(self) -> None:
        self._start_removal(self.targets(), permanent=True)

    def recycle_marked(self) -> None:
        self._start_removal(self._marked_targets(), permanent=False)

    def delete_marked_forever(self) -> None:
        self._start_removal(self._marked_targets(), permanent=True)

    def _marked_targets(self) -> list[DiskNode]:
        return self._outermost(list(self.marked.values())) if self.marked else self.targets()

    def _start_removal(self, nodes: list[DiskNode], *, permanent: bool) -> None:
        if not nodes or self._busy:
            return
        self._set_busy(True)

        def check() -> object:
            checks = [
                (node, self.service.check_delete(node, permanent=permanent)) for node in nodes
            ]
            return permanent, checks

        worker = Worker(check)
        worker.signals.finished.connect(self._on_checked)
        worker.signals.failed.connect(self._on_failed)
        QThreadPool.globalInstance().start(worker)

    def _explain_block(self, reason: str) -> str:
        key = f"analyzer.block_{reason}"
        text = tr(key)
        return tr("analyzer.block_other", reason=reason) if text == key else text

    def _confirm_removal(
        self,
        allowed: list[tuple[DiskNode, DeleteCheck]],
        refused: list[tuple[DiskNode, DeleteCheck]],
        permanent: bool,
    ) -> bool:
        nodes = [node for node, _ in allowed]
        size = format_bytes(sum(node.size for node in nodes))
        if len(nodes) == 1:
            key = "analyzer.confirm_forever" if permanent else "analyzer.confirm_body"
            body = tr(key, path=str(nodes[0].path), size=size)
        else:
            key = "analyzer.confirm_forever_many" if permanent else "analyzer.confirm_many"
            body = tr(key, count=len(nodes), names=self._names(nodes), size=size)
        for reason in sorted({reason for _, check in allowed for reason in check.warnings}):
            body += "\n\n" + tr(f"analyzer.warn_{reason}")
        if refused:
            names = ", ".join(node.name for node, _ in refused[:NAMES_SHOWN])
            body += "\n\n" + tr("analyzer.skipped", count=len(refused), names=names)
        title = tr("analyzer.delete_forever" if permanent else "analyzer.recycle")
        box = MessageBox(title, body, self.window())
        if permanent:
            box.yesButton.setText(tr("analyzer.delete_forever"))
            box.cancelButton.setText(tr("common.cancel"))
        return bool(box.exec())

    def _on_checked(self, payload: object) -> None:
        permanent, checks = cast(tuple[bool, list[tuple[DiskNode, DeleteCheck]]], payload)
        self._set_busy(False)
        allowed = [item for item in checks if item[1].allowed]
        refused = [item for item in checks if not item[1].allowed]
        if not allowed:
            reason = self._explain_block(refused[0][1].reason)
            self.blocked_label.setText(wrappable(reason))
            self.info("warning", reason)
            return
        if not self._confirm_removal(allowed, refused, permanent):
            return
        self._set_busy(True)
        remove = self.service.delete_permanently if permanent else self.service.recycle

        def run() -> object:
            return permanent, [(node, remove(node)) for node, _ in allowed]

        worker = Worker(run)
        worker.signals.finished.connect(self._on_removed)
        worker.signals.failed.connect(self._on_failed)
        QThreadPool.globalInstance().start(worker)

    def _on_removed(self, payload: object) -> None:
        permanent, results = cast(tuple[bool, list[tuple[DiskNode, DeleteCheck]]], payload)
        self._set_busy(False)
        removed = [node for node, result in results if result.allowed]
        failed = [(node, result) for node, result in results if not result.allowed]
        if failed:
            node, result = failed[0]
            message = self._explain_block(result.reason)
            if len(results) > 1:
                message = tr("analyzer.failed_many", count=len(failed), name=node.name) + (
                    " " + message
                )
            self.info("error", message)
        if not removed:
            return
        freed = sum(node.size for node in removed)
        self._forget(removed)
        self._show_item(None)
        self._show_capacity()
        done = "analyzer.deleted" if permanent else "analyzer.recycled"
        self.info("success", tr(done, size=format_bytes(freed)))

    def _forget(self, removed: list[DiskNode]) -> None:
        """Take deleted rows out in place: open folders and scrolling stay."""
        gone = {id(node) for node in removed}

        def lost(node: DiskNode | None) -> bool:
            while node is not None:
                if id(node) in gone:
                    return True
                node = node.parent
            return False

        # Decided before the nodes are unlinked from their parents.
        self.marked = {key: node for key, node in self.marked.items() if not lost(node)}
        folder = self.folder
        while folder is not None and lost(folder):
            folder = folder.parent
        dropped = {
            id(node): node
            for table in self.tables.values()
            for row in self._rows(table)
            if (node := row.data(0, Qt.ItemDataRole.UserRole)) is not None and lost(node)
        }
        for node in removed:
            remove_node(node)
        for name in ("folder", "largest", "search"):
            table = self.tables[name]
            table.blockSignals(True)
            for row in reversed(self._rows(table)):
                if id(row.data(0, Qt.ItemDataRole.UserRole)) in dropped:
                    (row.parent() or table.invisibleRootItem()).removeChild(row)
            table.clearSelection()
            table.blockSignals(False)
        self.insight.forget(dropped)
        if folder is not self.folder:
            if folder is not None:
                tab = self.tab
                self.open_folder(folder)
                self.show_tab(tab)  # stay where the user was
        elif folder is not None:
            self.treemap.set_folder(folder)
            self.crumbs.set_node(folder, format_bytes(folder.size))
            self._refresh_rows()
        self._sync_marks()

    @staticmethod
    def _rows(table: TreeWidget) -> list[QTreeWidgetItem]:
        """Every created row, parents before their children."""
        found: list[QTreeWidgetItem] = []
        stack = [table.invisibleRootItem()]
        while stack:
            row = stack.pop()
            for index in range(row.childCount()):
                child = row.child(index)
                found.append(child)
                stack.append(child)
        return found

    def _refresh_rows(self) -> None:
        """Sizes, shares and colours after something below them was removed."""
        folder = self.folder
        if folder is None:
            return
        table = self.tables["folder"]
        place = {id(node): index for index, node in enumerate(folder.children)}
        for row in self._rows(table):
            node = row.data(0, Qt.ItemDataRole.UserRole)
            if node is None:
                continue
            top = id(node) in place
            fill = branch_color(place[id(node)]) if top else self.treemap.color_of(node)
            glyph = FluentIcon.FOLDER if node.is_dir else FluentIcon.DOCUMENT
            row.setIcon(0, kind_icon(glyph, fill))
            row.setText(1, format_bytes(node.size))
            row.setText(FILES_COLUMN, format_count(node.files) if node.is_dir else "")
            row.setData(2, FRACTION_ROLE, node.share())
            row.setData(2, COLOR_ROLE, fill)
        table.viewport().update()

    # -- analysis of a whole folder ---------------------------------------------
    def analyze_folder(self) -> None:
        """What is largest here and what may go; the assistant comments on it."""
        if self.scan is None or self._analysing or self._busy:
            self.show_tab("insight")
            return
        chosen = self.current
        folder = chosen if chosen is not None and chosen.is_dir else self.folder
        if folder is None:
            return
        self._analysing = True
        self.show_tab("insight")
        self.insight.set_waiting(True)
        self._update_buttons()
        language = self.services.config.ui.language

        def find() -> object:
            safe, large = investigate(folder, language)
            return folder, safe + large

        worker = Worker(find)
        worker.signals.finished.connect(self._on_found)
        worker.signals.failed.connect(self._on_analysis_failed)
        QThreadPool.globalInstance().start(worker)

    def _on_found(self, payload: object) -> None:
        folder, findings = cast(tuple[DiskNode, list[Finding]], payload)
        advisor = self.services.get_advisor()
        language = self.services.config.ui.language
        candidates = candidates_for(findings)
        if candidates and self.services.config.llm.always_preview and not advisor.offline:
            prompt = advisor.preview(candidates, language=language)
            if prompt is not None and not confirm_payload(prompt, self.window(), self.services):
                self._analysing = False
                self.insight.set_waiting(False)
                self._update_buttons()
                return
        scan = self.scan

        def ask() -> object:
            return scan, folder, findings, advisor.analyze(candidates, language=language)

        worker = Worker(ask)
        worker.signals.finished.connect(self._on_advice)
        worker.signals.failed.connect(self._on_analysis_failed)
        QThreadPool.globalInstance().start(worker)

    def _on_advice(self, payload: object) -> None:
        scan, folder, findings, advice = cast(
            tuple[DiskScan, DiskNode, list[Finding], Advice], payload
        )
        self._analysing = False
        if scan is self.scan:
            # Something may have been deleted while the model was thinking.
            present = [item for item in findings if self._attached(item.node)]
            rows = merge(findings, advice)
            keep = {id(item.node) for item in present}
            self.insight.show_result(folder, [row for row in rows if id(row.node) in keep], advice)
            self._sync_marks()
        else:
            self.insight.clear()
        self._update_buttons()

    def _attached(self, node: DiskNode) -> bool:
        while node.parent is not None:
            if node not in node.parent.children:
                return False
            node = node.parent
        return self.scan is not None and node is self.scan.root

    def _on_analysis_failed(self, message: str) -> None:
        self._analysing = False
        self.insight.set_waiting(False)
        self._update_buttons()
        self.info("error", message)

    def select_safe(self) -> None:
        """Mark everything judged safe; deleting still needs its own button."""
        safe = {id(node) for node in self.insight.safe_nodes()}
        table = self.tables["insight"]
        table.blockSignals(True)
        table.clearSelection()
        for row in self._rows(table):
            row.setSelected(id(row.data(0, Qt.ItemDataRole.UserRole)) in safe)
        table.blockSignals(False)
        table.viewport().update()
        self._on_row("insight")

    # -- chat -----------------------------------------------------------------
    def _history(self) -> list[tuple[str, str]]:
        if self.current is None:
            return []
        return self._histories.setdefault(str(self.current.path), [])

    def _bubble(self, text: str, *, mine: bool, risk: str = "") -> None:
        bubble = Card(padding=10, name="bubbleUser" if mine else "bubbleAi")
        bubble.content.addWidget(Label("assistant.you" if mine else "assistant.ai", "accent"))
        body = Label(role="body", text=wrappable(text), wrap=True)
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
            if not confirm_payload(prompt, self.window(), self.services):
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

    def refresh_action(self) -> None:
        self.start_scan()

    def cancel_action(self) -> None:
        if self._busy:
            self._cancel_scan()

    def retranslate(self) -> None:
        super().retranslate()
        for name in TABS:
            self.tabs.widget(name).setText(tr(f"analyzer.tab_{name}"))
        self._set_headers()
        self._sync_marks()
        self.insight.retell()
        self.insight.set_waiting(self._analysing)
        self.input.setPlaceholderText(tr("analyzer.ask_placeholder"))
        self.search.setPlaceholderText(tr("analyzer.search"))
        self._summary()
        self._show_capacity()
        self.up_button.setToolTip(tr("analyzer.up"))
        chosen = self.chosen
        opened = [
            row.data(0, Qt.ItemDataRole.UserRole)
            for row in self._rows(self.tables["folder"])
            if row.isExpanded()
        ]
        self._fill_folder()
        for node in opened:
            self.reveal(node)
            if (row := self.tables["folder"].currentItem()) is not None:
                self._populate(row)
                row.setExpanded(True)
        if chosen:
            self.chosen = chosen
            self._show_selection()
        else:
            self._show_item(self.current)
