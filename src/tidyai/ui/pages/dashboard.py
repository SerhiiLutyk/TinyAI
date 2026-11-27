"""Dashboard — live system health, hardware cards and sparklines."""

from __future__ import annotations

from functools import partial
from typing import cast

from loguru import logger
from PySide6.QtCore import Qt, QThreadPool, QTimer
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QLabel, QVBoxLayout, QWidget
from qfluentwidgets import (
    FluentIcon,
    IndeterminateProgressRing,
    PrimaryPushButton,
    PushButton,
)

from tidyai.core.container import Services
from tidyai.core.db import ScanRecord
from tidyai.core.events import TOPIC_NAVIGATE
from tidyai.core.i18n import tr
from tidyai.core.utils import format_bytes, human_datetime
from tidyai.system.health import HealthReport, compute_health
from tidyai.system.models import SystemSnapshot
from tidyai.system.startup import StartupEntry
from tidyai.ui.theme import NEUTRAL, RISK_COLORS, SPACE_M, SPACE_S
from tidyai.ui.widgets.admin import AdminButton
from tidyai.ui.widgets.cards import (
    Card,
    HeroCard,
    IconBadge,
    InfoCard,
    Label,
    StatTile,
    clear_layout,
    make_clickable,
    translated,
)
from tidyai.ui.widgets.charts import HealthRing, MiniBar, SparklineChart
from tidyai.ui.widgets.guide import AdviceCard, WelcomeCard, main_advice
from tidyai.ui.widgets.page import Page
from tidyai.ui.widgets.workers import Worker

COMPONENT_COLORS = {
    "good": RISK_COLORS["safe"],
    "warn": RISK_COLORS["review"],
    "bad": RISK_COLORS["keep"],
    "unknown": NEUTRAL,
}

COMPONENT_LABEL_KEYS = {
    "disk": "health.disk",
    "ram": "health.ram",
    "startup": "health.startup",
    "junk": "health.junk",
    "smart": "health.smart",
}


def _usage_color(fraction: float, *, warn: float, bad: float) -> str | None:
    if fraction > bad:
        return RISK_COLORS["keep"]
    if fraction > warn:
        return RISK_COLORS["review"]
    return None


def uptime_text(seconds: float) -> str:
    """Time since boot in the interface language."""
    minutes = int(max(0.0, seconds)) // 60
    days, minutes = divmod(minutes, 1440)
    hours, minutes = divmod(minutes, 60)
    if days:
        return tr("common.uptime_days", days=days, hours=hours)
    if hours:
        return tr("common.uptime_hours", hours=hours, minutes=minutes)
    return tr("common.uptime_minutes", minutes=minutes)


class DisksCard(Card):
    """Storage card listing each fixed volume with usage and SMART state."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, padding=18, hoverable=True)
        self.setMinimumHeight(132)
        header = QHBoxLayout()
        header.setSpacing(14)
        header.addWidget(IconBadge(FluentIcon.SAVE), 0, Qt.AlignmentFlag.AlignTop)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(Label("dashboard.disks", "caption"))
        self.summary = Label(role="strong", text="—", wrap=True)
        titles.addWidget(self.summary)
        header.addLayout(titles, 1)
        self.content.addLayout(header)
        self._rows = QVBoxLayout()
        self._rows.setSpacing(5)
        self.content.addLayout(self._rows)
        self.content.addStretch(1)
        self._widgets: dict[str, tuple[Label, MiniBar]] = {}

    def update_disks(self, snapshot: SystemSnapshot) -> None:
        disks = snapshot.disks[:4]
        if list(self._widgets) != [disk.device for disk in disks]:
            clear_layout(self._rows)
            self._widgets = {}
            for disk in disks:
                label = Label(role="caption")
                bar = MiniBar(height=5)
                self._rows.addWidget(label)
                self._rows.addWidget(bar)
                self._widgets[disk.device] = (label, bar)
        self.summary.setText(
            tr(
                "dashboard.disk_summary",
                free=format_bytes(snapshot.total_free_bytes),
                total=format_bytes(snapshot.total_disk_bytes),
            )
        )
        for disk in disks:
            label, bar = self._widgets[disk.device]
            label.setText(
                tr("dashboard.disk_row", letter=disk.label, type=disk.media_type)
                + "  —  "
                + tr(
                    "dashboard.disk_row_value",
                    free=format_bytes(disk.free_bytes),
                    total=format_bytes(disk.total_bytes),
                )
            )
            used = 1.0 - disk.free_bytes / disk.total_bytes if disk.total_bytes else 0.0
            bar.set_fraction(used, _usage_color(used, warn=0.8, bad=0.9))


#: Where a part of the health score can be improved.
COMPONENT_PAGES = {"disk": "analyzer", "ram": "memory", "startup": "optimizer", "junk": "cleaner"}


class DashboardPage(Page):
    def __init__(self, services: Services, parent: QWidget | None = None) -> None:
        super().__init__("dashboard.title", "dashboard.subtitle", max_width=1560, parent=parent)
        self.services = services
        self.admin = AdminButton(services)
        self.add_header_action(self.admin)
        self._collector = services.get_collector()
        self._snapshot: SystemSnapshot | None = None
        self._health: HealthReport | None = None
        self._startup_count = 0
        self._last_scan: ScanRecord | None = None
        self._loading = False
        self._tick_count = 0
        self._build_ui()
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._tick)
        self._refresh_history()

    # -- UI construction ------------------------------------------------
    def _build_ui(self) -> None:
        self.welcome = WelcomeCard(self._welcome_done)
        self.welcome.chosen.connect(self._navigate)
        self.welcome.setVisible(not self.services.config.ui.welcome_done)
        self.body.addWidget(self.welcome)
        self.advice = AdviceCard()
        self.advice.chosen.connect(self._navigate)
        self.body.addWidget(self.advice)
        self.body.addWidget(self._build_hero())

        self._tiles_grid = QGridLayout()
        self._tiles_grid.setSpacing(SPACE_M)
        self.tile_startup = StatTile("dashboard.startup_items", FluentIcon.POWER_BUTTON)
        self.tile_space = StatTile("dashboard.free_space", FluentIcon.PIE_SINGLE)
        self.tile_smart = StatTile("dashboard.smart", FluentIcon.HEART)
        self.tile_uptime = StatTile("dashboard.uptime", FluentIcon.STOP_WATCH)
        self._tiles = (self.tile_startup, self.tile_space, self.tile_smart, self.tile_uptime)
        self._tile_columns = 0
        self._relayout_tiles(4)
        self.body.addLayout(self._tiles_grid)
        for tile, page in ((self.tile_startup, "optimizer"), (self.tile_space, "analyzer")):
            make_clickable(tile, partial(self._navigate, page), "dashboard.open_hint")

        self.body.addWidget(Label("dashboard.hardware", "heading"))

        self._hardware_grid = QGridLayout()
        self._hardware_grid.setHorizontalSpacing(SPACE_M)
        self._hardware_grid.setVerticalSpacing(SPACE_M)
        self.cpu_card = InfoCard("dashboard.cpu", FluentIcon.SPEED_HIGH)
        self.ram_card = InfoCard("dashboard.ram", FluentIcon.TILES)
        self.gpu_card = InfoCard("dashboard.gpu", FluentIcon.PHOTO)
        self.disks_card = DisksCard()
        self.os_card = InfoCard("dashboard.os", FluentIcon.APPLICATION)
        self.board_card = InfoCard("dashboard.motherboard", FluentIcon.DEVELOPER_TOOLS)
        self._hardware_cards: list[QWidget] = [
            self.cpu_card,
            self.ram_card,
            self.gpu_card,
            self.disks_card,
            self.os_card,
            self.board_card,
        ]
        self._grid_columns = 0
        self._relayout_hardware(3)
        self.body.addLayout(self._hardware_grid)

        chart_card = Card(padding=20)
        chart_card.setMinimumHeight(220)
        header = QHBoxLayout()
        header.setSpacing(SPACE_S)
        header.addWidget(Label("dashboard.live_chart", "heading"))
        header.addStretch(1)
        for key, series in (
            ("dashboard.cpu", "cpu"),
            ("dashboard.ram", "ram"),
            ("dashboard.disk_read_write", "disk"),
        ):
            dot = QLabel("●")
            dot.setStyleSheet(f"color: {SparklineChart.COLORS[series]}; font-size: 11px;")
            header.addSpacing(SPACE_S)
            header.addWidget(dot)
            header.addWidget(Label(key, "caption"))
        chart_card.content.addLayout(header)
        self.sparkline = SparklineChart(capacity=60)
        chart_card.content.addWidget(self.sparkline, 1)
        self.body.addWidget(chart_card)
        self.body.addStretch(1)

    def _build_hero(self) -> Card:
        card = HeroCard(padding=26)
        layout = QHBoxLayout()
        layout.setSpacing(32)

        health_column = QVBoxLayout()
        health_column.setSpacing(2)
        self.health_ring = HealthRing()
        self.health_ring.setToolTip(tr("dashboard.health_hint"))
        health_column.addWidget(self.health_ring, 0, Qt.AlignmentFlag.AlignHCenter)
        self.health_band = Label(role="heading", text="—")
        self.health_band.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        note = Label("dashboard.health_score", "caption")
        note.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        health_column.addWidget(self.health_band)
        health_column.addWidget(note)
        layout.addLayout(health_column, 0)

        components = QVBoxLayout()
        components.setSpacing(11)
        components.addStretch(1)
        components.addWidget(Label("dashboard.health_breakdown", "overline"))
        self._component_widgets: dict[str, tuple[MiniBar, Label]] = {}
        for key in ("disk", "ram", "startup", "junk", "smart"):
            row = QHBoxLayout()
            row.setSpacing(12)
            label = Label(COMPONENT_LABEL_KEYS[key], "muted")
            label.setMinimumWidth(160)
            bar = MiniBar(height=7)
            value = Label(role="caption", text="—")
            value.setMinimumWidth(48)
            value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            row.addWidget(label, 0)
            row.addWidget(bar, 1)
            row.addWidget(value, 0)
            holder_row = QWidget()
            holder_row.setObjectName("transparent")
            row.setContentsMargins(0, 0, 0, 0)
            holder_row.setLayout(row)
            if page := COMPONENT_PAGES.get(key):
                make_clickable(holder_row, partial(self._navigate, page), "dashboard.open_hint")
            components.addWidget(holder_row)
            self._component_widgets[key] = (bar, value)
        components.addStretch(1)
        layout.addLayout(components, 1)

        actions = QVBoxLayout()
        actions.setSpacing(SPACE_S)
        free_row = QHBoxLayout()
        free_row.addWidget(Label("dashboard.can_free", "overline"))
        free_row.addStretch(1)
        self.loading_ring = IndeterminateProgressRing(start=False)
        self.loading_ring.setFixedSize(20, 20)
        self.loading_ring.setStrokeWidth(3)
        self.loading_ring.setVisible(False)
        free_row.addWidget(self.loading_ring)
        actions.addStretch(1)
        actions.addLayout(free_row)
        self.free_value = Label(role="display", text="—")
        actions.addWidget(self.free_value)
        self.last_scan_label = Label(role="caption", wrap=True)
        actions.addWidget(self.last_scan_label)
        actions.addSpacing(SPACE_S)
        self.scan_button = translated(
            PrimaryPushButton(FluentIcon.SEARCH, ""), "dashboard.scan_now"
        )
        self.scan_button.setMinimumHeight(40)
        self.scan_button.clicked.connect(lambda: self._navigate("cleaner"))
        self.optimize_button = translated(
            PushButton(FluentIcon.SPEED_HIGH, ""), "dashboard.optimize_now"
        )
        self.optimize_button.setMinimumHeight(40)
        self.optimize_button.clicked.connect(lambda: self._navigate("optimizer"))
        actions.addWidget(self.scan_button)
        actions.addWidget(self.optimize_button)
        actions.addStretch(1)
        holder = QWidget()
        holder.setLayout(actions)
        holder.setFixedWidth(248)
        layout.addWidget(holder, 0)
        card.content.addLayout(layout)
        return card

    def _relayout_hardware(self, columns: int) -> None:
        if columns == self._grid_columns:
            return
        while self._hardware_grid.count():
            self._hardware_grid.takeAt(0)
        for index, widget in enumerate(self._hardware_cards):
            self._hardware_grid.addWidget(widget, index // columns, index % columns)
        for column in range(3):
            self._hardware_grid.setColumnStretch(column, 1 if column < columns else 0)
        self._grid_columns = columns

    def _relayout_tiles(self, columns: int) -> None:
        if columns == self._tile_columns:
            return
        while self._tiles_grid.count():
            self._tiles_grid.takeAt(0)
        for index, tile in enumerate(self._tiles):
            self._tiles_grid.addWidget(tile, index // columns, index % columns)
        for column in range(4):
            self._tiles_grid.setColumnStretch(column, 1 if column < columns else 0)
        self._tile_columns = columns

    def resizeEvent(self, event: object) -> None:
        super().resizeEvent(event)  # type: ignore[arg-type]
        self._relayout_tiles(2 if self.width() < 880 else 4)
        self._relayout_hardware(2 if self.width() - 64 < 900 else 3)

    # -- data loading ---------------------------------------------------
    def on_shown(self) -> None:
        self._refresh_history()
        if self._snapshot is None:
            if not self._loading:
                self._load_data()
            return
        self._recompute_health()
        self._timer.start()

    def showEvent(self, event: object) -> None:
        super().showEvent(event)  # type: ignore[arg-type]
        self.on_shown()

    def hideEvent(self, event: object) -> None:
        super().hideEvent(event)  # type: ignore[arg-type]
        self._timer.stop()

    def _load_data(self) -> None:
        self._loading = True
        self.loading_ring.setVisible(True)
        self.loading_ring.start()

        def load() -> tuple[SystemSnapshot, list[StartupEntry]]:
            snapshot = self._collector.collect_static()
            try:
                entries = self.services.startup_entries(include_tasks=False, check_exists=False)
            except Exception as exc:  # pragma: no cover - registry oddities
                logger.debug("Startup collection failed: {}", exc)
                entries = []
            return snapshot, entries

        worker = Worker(load)
        worker.signals.finished.connect(self._on_data_loaded)
        worker.signals.failed.connect(self._on_data_failed)
        QThreadPool.globalInstance().start(worker)

    def _stop_loading(self) -> None:
        self._loading = False
        self.loading_ring.stop()
        self.loading_ring.setVisible(False)

    def _on_data_loaded(self, payload: object) -> None:
        snapshot, entries = cast(tuple[SystemSnapshot, list[StartupEntry]], payload)
        self._snapshot = snapshot
        self._startup_count = len(entries)
        self._stop_loading()
        self._refresh_history()
        self._populate_static(snapshot)
        self._recompute_health()
        self._update_live(snapshot)
        if self.isVisible():
            self._timer.start()
        if snapshot.warnings:
            logger.debug("System info warnings: {}", snapshot.warnings)

    def _on_data_failed(self, message: str) -> None:
        self._stop_loading()
        self.info("error", tr("errors.scanner_failed", error=message))

    def _refresh_history(self) -> None:
        try:
            scans = self.services.db.list_scans(limit=10)
        except Exception as exc:  # pragma: no cover - database failure
            logger.debug("History unavailable: {}", exc)
            scans = []
        self._last_scan = next((scan for scan in scans if scan.status == "complete"), None)
        if self._last_scan is None:
            self.last_scan_label.setText(tr("dashboard.recommend_scan"))
            self.free_value.setText("—")
            return
        remaining = max(0, self._last_scan.total_size_bytes - self._last_scan.freed_bytes)
        self.free_value.setText(format_bytes(remaining))
        stamp = human_datetime(self._last_scan.finished_at or self._last_scan.started_at)
        summary = tr("dashboard.summary_free", count=self._last_scan.item_count)
        self.last_scan_label.setText(f"{summary}\n{stamp}")

    # -- rendering ------------------------------------------------------
    def _populate_static(self, snapshot: SystemSnapshot) -> None:
        cpu = snapshot.cpu
        self.cpu_card.set_value(cpu.model, self._cpu_detail(snapshot))

        gpu = snapshot.primary_gpu
        gpu_detail = []
        if gpu.vram_mb:
            gpu_detail.append(tr("dashboard.vram", gb=f"{gpu.vram_mb / 1024:.1f}"))
        if gpu.driver_version:
            gpu_detail.append(tr("dashboard.driver", version=gpu.driver_version))
        self.gpu_card.set_value(gpu.name, " · ".join(gpu_detail) or tr("common.na"))

        self.disks_card.update_disks(snapshot)

        os_info = snapshot.os
        os_name = " ".join(part for part in (os_info.name, os_info.version) if part).strip()
        self.os_card.set_value(os_name or tr("common.na"), self._os_detail(snapshot))

        board = snapshot.motherboard
        board_name = " ".join(part for part in (board.manufacturer, board.product) if part)
        bios = " ".join(part for part in (board.bios_vendor, board.bios_version) if part)
        if board.bios_date:
            bios += f" ({board.bios_date})"
        self.board_card.set_value(board_name or tr("common.na"), bios or tr("common.na"))

    def _cpu_detail(self, snapshot: SystemSnapshot) -> str:
        cpu = snapshot.cpu
        detail = tr(
            "dashboard.cpu_detail",
            cores=cpu.physical_cores,
            threads=cpu.logical_cores,
            usage=f"{cpu.usage_pct:.0f}",
        )
        if cpu.base_clock_mhz:
            detail += f" · {cpu.base_clock_mhz / 1000:.1f}"
            if cpu.boost_clock_mhz:
                detail += f"–{cpu.boost_clock_mhz / 1000:.1f}"
            detail += " GHz"
        return detail

    def _os_detail(self, snapshot: SystemSnapshot) -> str:
        return tr(
            "dashboard.build_uptime",
            build=snapshot.os.build or tr("common.na"),
            uptime=uptime_text(snapshot.os.uptime_seconds),
        )

    def _recompute_health(self) -> None:
        if self._snapshot is None:
            return
        junk = None
        if self._last_scan is not None:
            junk = max(0, self._last_scan.total_size_bytes - self._last_scan.freed_bytes)
        self._health = compute_health(
            self._snapshot,
            startup_count=self._startup_count,
            junk_bytes=junk,
        )
        if self.health_ring._target != self._health.score:
            self.health_ring.set_score(self._health.score, self._health.band)
        self.health_band.setText(tr(f"dashboard.health_{self._health.band}"))
        for component in self._health.components:
            widgets = self._component_widgets.get(component.key)
            if widgets is None:
                continue
            bar, value = widgets
            bar.set_fraction(component.fraction, COMPONENT_COLORS.get(component.status))
            value.setText(f"{component.score}/{component.max_score}")
            value.setToolTip(component.detail)
        self.tile_startup.set_value(str(self._startup_count))
        free = self._snapshot.total_free_bytes
        self.tile_space.set_value(format_bytes(free) if free else tr("common.na"))
        self.advice.show_advice(
            main_advice(self._snapshot, junk=junk, startup_count=self._startup_count)
        )
        smart_states = {disk.smart for disk in self._snapshot.disks}
        if "failing" in smart_states:
            smart_text = tr("health.bad")
        elif "warning" in smart_states:
            smart_text = tr("health.warn")
        elif smart_states == {"ok"}:
            smart_text = tr("health.good")
        else:
            smart_text = tr("common.na")
        self.tile_smart.set_value(smart_text)
        self.tile_uptime.set_value(uptime_text(self._snapshot.os.uptime_seconds))

    def _update_live(self, snapshot: SystemSnapshot) -> None:
        cpu = snapshot.cpu
        memory = snapshot.memory
        self.cpu_card.set_value(cpu.model, self._cpu_detail(snapshot))
        self.cpu_card.set_bar(cpu.usage_pct / 100.0)
        ram_detail = tr("dashboard.ram_detail", usage=f"{memory.usage_pct:.0f}")
        if memory.speed_mhz:
            ram_detail += tr("dashboard.speed_suffix", speed=memory.speed_mhz)
        self.ram_card.set_value(
            f"{format_bytes(memory.used_bytes)} / {format_bytes(memory.total_bytes)}",
            ram_detail,
        )
        used = memory.usage_pct / 100.0
        self.ram_card.set_bar(used, _usage_color(used, warn=0.75, bad=0.9))
        self.disks_card.update_disks(snapshot)
        self.os_card.detail.setText(self._os_detail(snapshot))
        read_rate, write_rate = self._collector.disk_io_rates()
        disk_mbps = min(100.0, (read_rate + write_rate) / (1024 * 1024))
        self.sparkline.append(cpu.usage_pct, memory.usage_pct, disk_mbps)
        self.tile_uptime.set_value(uptime_text(snapshot.os.uptime_seconds))

    def _tick(self) -> None:
        # Nothing to measure for while nobody can see the numbers.
        if self._snapshot is None or self.window().isMinimized():
            return
        self._snapshot = self._collector.refresh_live(self._snapshot)
        self._update_live(self._snapshot)
        self._tick_count += 1
        if self._tick_count % 5 == 0:
            self._recompute_health()

    def retranslate(self) -> None:
        super().retranslate()
        self.health_ring.setToolTip(tr("dashboard.health_hint"))
        self._refresh_history()
        if self._snapshot is not None:
            self._populate_static(self._snapshot)
            self._recompute_health()

    def _welcome_done(self) -> None:
        self.services.config.ui.welcome_done = True
        self.services.save()

    def _navigate(self, page: str) -> None:
        self.services.bus.publish(TOPIC_NAVIGATE, page)
