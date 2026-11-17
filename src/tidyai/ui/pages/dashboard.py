"""Dashboard — live system health, hardware cards and sparklines."""

from __future__ import annotations

from collections.abc import Callable
from typing import cast

from loguru import logger
from PySide6.QtCore import Qt, QThreadPool, QTimer
from PySide6.QtWidgets import (
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    FluentIcon,
    IndeterminateProgressRing,
    InfoBar,
    InfoBarPosition,
    PrimaryPushButton,
    PushButton,
    StrongBodyLabel,
)

from tidyai.core.container import Services
from tidyai.core.db import ScanRecord
from tidyai.core.events import TOPIC_NAVIGATE
from tidyai.core.i18n import tr
from tidyai.core.utils import format_bytes, human_datetime
from tidyai.system.hardware import SystemInfoCollector, format_uptime
from tidyai.system.health import HealthReport, compute_health
from tidyai.system.models import SystemSnapshot
from tidyai.system.startup import StartupEntry, collect_startup_entries
from tidyai.ui.theme import RISK_COLORS, SPACE_M, accent_text, subtle_text
from tidyai.ui.widgets.cards import (
    GlassCard,
    IconBadge,
    InfoCard,
    ListRow,
    StatTile,
)
from tidyai.ui.widgets.charts import HealthRing, MiniBar, SparklineChart
from tidyai.ui.widgets.page import Page
from tidyai.ui.widgets.workers import Worker

COMPONENT_COLORS = {
    "good": RISK_COLORS["safe"],
    "warn": RISK_COLORS["review"],
    "bad": RISK_COLORS["keep"],
    "unknown": "#8A949E",
}

COMPONENT_LABEL_KEYS = {
    "disk": "health.disk",
    "ram": "health.ram",
    "startup": "health.startup",
    "junk": "health.junk",
    "smart": "health.smart",
}


class DisksCard(GlassCard):
    """Storage card listing each fixed volume with usage and SMART state."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(150)
        header = QHBoxLayout()
        header.setSpacing(10)
        header.addWidget(IconBadge("▤"), 0, Qt.AlignmentFlag.AlignTop)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        caption = CaptionLabel(tr("dashboard.disks"))
        caption.setStyleSheet(f"color: {subtle_text()};")
        self.summary = BodyLabel("—")
        self.summary.setStyleSheet("font-size: 15px; font-weight: 600;")
        titles.addWidget(caption)
        titles.addWidget(self.summary)
        header.addLayout(titles, 1)
        self.content.addLayout(header)
        self._rows = QVBoxLayout()
        self._rows.setSpacing(6)
        self.content.addLayout(self._rows)
        self.content.addStretch(1)
        self._bars: list[MiniBar] = []
        self._labels: list[ListRow] = []

    def update_disks(self, snapshot: SystemSnapshot) -> None:
        while self._rows.count():
            item = self._rows.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._bars.clear()
        self._labels.clear()
        total = snapshot.total_disk_bytes
        free = snapshot.total_free_bytes
        self.summary.setText(
            tr("dashboard.disk_summary", free=format_bytes(free), total=format_bytes(total))
        )
        for disk in snapshot.disks[:4]:
            label = ListRow(
                tr("dashboard.disk_row", letter=disk.label, type=disk.media_type),
                tr(
                    "dashboard.disk_row_value",
                    free=format_bytes(disk.free_bytes),
                    total=format_bytes(disk.total_bytes),
                ),
            )
            self._rows.addWidget(label)
            bar = MiniBar(height=5)
            used_fraction = 1.0 - (disk.free_bytes / disk.total_bytes if disk.total_bytes else 0.0)
            color = accent_text()
            if used_fraction > 0.9:
                color = RISK_COLORS["keep"]
            elif used_fraction > 0.8:
                color = RISK_COLORS["review"]
            bar.set_fraction(used_fraction, color)
            self._rows.addWidget(bar)


class DashboardPage(Page):
    def __init__(self, services: Services, parent: QWidget | None = None) -> None:
        super().__init__("dashboard.title", "dashboard.subtitle", parent=parent)
        self.services = services
        injected = services.collector
        self._collector: SystemInfoCollector = (
            cast(SystemInfoCollector, injected) if injected is not None else SystemInfoCollector()
        )
        loader = services.startup_loader or collect_startup_entries
        self._startup_loader: Callable[..., list[StartupEntry]] = loader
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
        self._hero = self._build_hero()
        self.body.addWidget(self._hero)

        tiles = QHBoxLayout()
        tiles.setSpacing(SPACE_M)
        self.tile_startup = StatTile("dashboard.startup_items", "↻")
        self.tile_junk = StatTile("dashboard.junk_found", "◍")
        self.tile_smart = StatTile("dashboard.smart", "✓")
        self.tile_uptime = StatTile("dashboard.uptime", "◷")
        for tile in (self.tile_startup, self.tile_junk, self.tile_smart, self.tile_uptime):
            tiles.addWidget(tile, 1)
        self.body.addLayout(tiles)

        hardware_title = BodyLabel(tr("dashboard.hardware"))
        hardware_title.setStyleSheet("font-size: 16px; font-weight: 600;")
        self.body.addWidget(hardware_title)

        self._hardware_grid = QGridLayout()
        self._hardware_grid.setHorizontalSpacing(SPACE_M)
        self._hardware_grid.setVerticalSpacing(SPACE_M)
        self.cpu_card = InfoCard("dashboard.cpu", "▦")
        self.ram_card = InfoCard("dashboard.ram", "▥")
        self.gpu_card = InfoCard("dashboard.gpu", "▧")
        self.disks_card = DisksCard()
        self.os_card = InfoCard("dashboard.os", "▣")
        self.board_card = InfoCard("dashboard.motherboard", "⌘")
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

        chart_card = GlassCard()
        chart_card.setMinimumHeight(210)
        header = QHBoxLayout()
        title = BodyLabel(tr("dashboard.live_chart"))
        title.setStyleSheet("font-size: 15px; font-weight: 600;")
        header.addWidget(title)
        header.addStretch(1)
        for key, color in (
            ("dashboard.cpu", SparklineChart.COLORS["cpu"]),
            ("dashboard.ram", SparklineChart.COLORS["ram"]),
            ("dashboard.disk_read_write", SparklineChart.COLORS["disk"]),
        ):
            dot = QLabel("●")
            dot.setStyleSheet(f"color: {color}; font-size: 10px;")
            legend = CaptionLabel(tr(key))
            legend.setStyleSheet(f"color: {subtle_text()};")
            header.addWidget(dot)
            header.addWidget(legend)
            header.addSpacing(SPACE_M)
        chart_card.content.addLayout(header)
        self.sparkline = SparklineChart(capacity=60)
        chart_card.content.addWidget(self.sparkline, 1)
        self.body.addWidget(chart_card)
        self.body.addStretch(1)

    def _build_hero(self) -> GlassCard:
        card = GlassCard(padding=26)
        layout = QHBoxLayout()
        layout.setSpacing(28)

        health_column = QVBoxLayout()
        health_column.setSpacing(4)
        self.health_ring = HealthRing()
        self.health_ring.setToolTip(tr("dashboard.health_hint"))
        health_column.addWidget(self.health_ring, 0, Qt.AlignmentFlag.AlignHCenter)
        self.health_band = StrongBodyLabel(tr("dashboard.health_good"))
        self.health_band.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.health_band.setStyleSheet("font-size: 17px; font-weight: 600;")
        health_note = CaptionLabel(tr("dashboard.health_score"))
        health_note.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        health_note.setStyleSheet(f"color: {subtle_text()};")
        health_column.addWidget(self.health_band)
        health_column.addWidget(health_note)
        layout.addLayout(health_column, 0)

        components = QVBoxLayout()
        components.setSpacing(10)
        components_title = CaptionLabel(tr("dashboard.health_breakdown").upper())
        components_title.setStyleSheet(f"color: {subtle_text()}; font-weight: 600;")
        components.addWidget(components_title)
        self._component_widgets: dict[str, tuple[MiniBar, CaptionLabel]] = {}
        for key in ("disk", "ram", "startup", "junk", "smart"):
            row = QHBoxLayout()
            row.setSpacing(10)
            label = CaptionLabel(tr(COMPONENT_LABEL_KEYS[key]))
            label.setMinimumWidth(148)
            label.setStyleSheet(f"color: {subtle_text()};")
            bar = MiniBar(height=6)
            value = CaptionLabel("—")
            value.setMinimumWidth(58)
            value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            row.addWidget(label, 0)
            row.addWidget(bar, 1)
            row.addWidget(value, 0)
            components.addLayout(row)
            self._component_widgets[key] = (bar, value)
        components.addStretch(1)
        layout.addLayout(components, 1)

        actions = QVBoxLayout()
        actions.setSpacing(10)
        self.loading_ring = IndeterminateProgressRing()
        self.loading_ring.setFixedSize(22, 22)
        self.loading_ring.setVisible(False)
        ring_row = QHBoxLayout()
        ring_row.addStretch(1)
        ring_row.addWidget(self.loading_ring)
        actions.addLayout(ring_row)

        self.scan_button = PrimaryPushButton(FluentIcon.SEARCH, tr("dashboard.scan_now"))
        self.scan_button.setMinimumHeight(38)
        self.scan_button.setToolTip(tr("cleaner.subtitle"))
        self.scan_button.clicked.connect(lambda: self._navigate("cleaner"))
        self.optimize_button = PushButton(FluentIcon.SPEED_HIGH, tr("dashboard.optimize_now"))
        self.optimize_button.setMinimumHeight(38)
        self.optimize_button.setToolTip(tr("optimizer.subtitle"))
        self.optimize_button.clicked.connect(lambda: self._navigate("optimizer"))
        actions.addWidget(self.scan_button)
        actions.addWidget(self.optimize_button)

        self.free_value = StrongBodyLabel("—")
        self.free_value.setStyleSheet(f"font-size: 22px; color: {accent_text()}; font-weight: 600;")
        self.free_caption = CaptionLabel(tr("dashboard.can_free"))
        self.free_caption.setStyleSheet(f"color: {subtle_text()};")
        self.last_scan_label = CaptionLabel(tr("dashboard.never_scanned"))
        self.last_scan_label.setStyleSheet(f"color: {subtle_text()};")
        self.last_scan_label.setWordWrap(True)
        actions.addSpacing(4)
        actions.addWidget(self.free_caption)
        actions.addWidget(self.free_value)
        actions.addWidget(self.last_scan_label)
        actions.addStretch(1)
        action_widget = QWidget()
        action_widget.setLayout(actions)
        action_widget.setFixedWidth(252)
        layout.addWidget(action_widget, 0)
        card.content.addLayout(layout)
        return card

    def _relayout_hardware(self, columns: int) -> None:
        if columns == self._grid_columns:
            return
        while self._hardware_grid.count():
            self._hardware_grid.takeAt(0)
        for index, widget in enumerate(self._hardware_cards):
            self._hardware_grid.addWidget(widget, index // columns, index % columns)
        for column in range(columns):
            self._hardware_grid.setColumnStretch(column, 1)
        self._grid_columns = columns

    def resizeEvent(self, event: object) -> None:
        super().resizeEvent(event)  # type: ignore[arg-type]
        available = self.width() - 64
        columns = 2 if available < 940 else 3
        self._relayout_hardware(columns)

    # -- data loading ---------------------------------------------------
    def on_shown(self) -> None:
        self._refresh_history()
        if self._snapshot is None and not self._loading:
            self._load_data()
        self._timer.start()

    def showEvent(self, event: object) -> None:
        super().showEvent(event)  # type: ignore[arg-type]
        self.on_shown()

    def hideEvent(self, event: object) -> None:
        super().hideEvent(event)  # type: ignore[arg-type]
        self._timer.stop()

    def _load_data(self) -> None:
        self._loading = True
        self.loading_ring.start()
        self.loading_ring.setVisible(True)
        self.scan_button.setEnabled(False)

        def load() -> tuple[SystemSnapshot, list[StartupEntry]]:
            snapshot = self._collector.collect_static()
            try:
                entries = self._startup_loader(include_tasks=False, check_exists=False)
            except Exception as exc:  # pragma: no cover - registry oddities
                logger.debug("Startup collection failed: {}", exc)
                entries = []
            return snapshot, entries

        worker = Worker(load)
        worker.signals.finished.connect(self._on_data_loaded)
        worker.signals.failed.connect(self._on_data_failed)
        QThreadPool.globalInstance().start(worker)

    def _on_data_loaded(self, payload: object) -> None:
        snapshot, entries = cast(tuple[SystemSnapshot, list[StartupEntry]], payload)
        self._snapshot = snapshot
        self._startup_count = len(entries)
        self._loading = False
        self.loading_ring.stop()
        self.loading_ring.setVisible(False)
        self.scan_button.setEnabled(True)
        self._refresh_history()
        self._populate_static(snapshot)
        self._recompute_health()
        self._update_live(snapshot)
        self._timer.start()
        if snapshot.warnings:
            logger.debug("System info warnings: {}", snapshot.warnings)

    def _on_data_failed(self, message: str) -> None:
        self._loading = False
        self.loading_ring.stop()
        self.loading_ring.setVisible(False)
        self.scan_button.setEnabled(True)
        InfoBar.error(
            title=tr("common.error"),
            content=tr("errors.scanner_failed", error=message),
            parent=self.window(),
            position=InfoBarPosition.TOP_RIGHT,
            duration=4000,
        )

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
        self.free_value.setText(format_bytes(self._last_scan.total_size_bytes))
        stamp = human_datetime(self._last_scan.finished_at or self._last_scan.started_at)
        summary = tr(
            "dashboard.summary_free",
            size=format_bytes(self._last_scan.total_size_bytes),
            count=self._last_scan.item_count,
        )
        self.last_scan_label.setText(summary + f"\n{stamp}")

    # -- rendering ------------------------------------------------------
    def _populate_static(self, snapshot: SystemSnapshot) -> None:
        cpu = snapshot.cpu
        freq = ""
        if cpu.base_clock_mhz:
            freq = f" · {cpu.base_clock_mhz / 1000:.1f} GHz"
            if cpu.boost_clock_mhz:
                freq += f" / {cpu.boost_clock_mhz / 1000:.1f} GHz"
        self.cpu_card.set_value(
            cpu.model,
            tr("dashboard.cores", cores=cpu.physical_cores, threads=cpu.logical_cores) + freq,
        )
        self.cpu_card.set_bar(cpu.usage_pct / 100.0, accent_text())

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
        self.os_card.set_value(
            os_name or tr("common.na"),
            tr(
                "dashboard.build_uptime",
                build=os_info.build or tr("common.na"),
                uptime=format_uptime(os_info.uptime_seconds),
            ),
        )

        board = snapshot.motherboard
        board_name = " ".join(part for part in (board.manufacturer, board.product) if part)
        bios = " ".join(part for part in (board.bios_vendor, board.bios_version) if part)
        if board.bios_date:
            bios += f" ({board.bios_date})"
        self.board_card.set_value(board_name or tr("common.na"), bios or tr("common.na"))

    def _recompute_health(self) -> None:
        if self._snapshot is None:
            return
        junk = self._last_scan.total_size_bytes if self._last_scan is not None else None
        self._health = compute_health(
            self._snapshot,
            startup_count=self._startup_count,
            junk_bytes=junk,
        )
        self.health_ring.set_score(self._health.score, self._health.band)
        self.health_band.setText(tr(f"dashboard.health_{self._health.band}"))
        for component in self._health.components:
            widgets = self._component_widgets.get(component.key)
            if widgets is None:
                continue
            bar, value = widgets
            color = COMPONENT_COLORS.get(component.status, accent_text())
            bar.set_fraction(component.fraction, color)
            value.setText(f"{component.score}/{component.max_score}")
            value.setToolTip(component.detail)
        self.tile_startup.set_value(str(self._startup_count))
        self.tile_junk.set_value(format_bytes(junk) if junk is not None else tr("common.na"))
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
        self.tile_uptime.set_value(format_uptime(self._snapshot.os.uptime_seconds))

    def _update_live(self, snapshot: SystemSnapshot) -> None:
        cpu = snapshot.cpu
        memory = snapshot.memory
        self.cpu_card.title_value.setText(cpu.model)
        self.cpu_card.set_bar(cpu.usage_pct / 100.0, accent_text())
        self.cpu_card.detail.setText(
            tr(
                "dashboard.cpu_detail",
                cores=cpu.physical_cores,
                threads=cpu.logical_cores,
                usage=f"{cpu.usage_pct:.0f}",
            )
        )
        ram_detail = tr("dashboard.ram_detail", usage=f"{memory.usage_pct:.0f}")
        if memory.speed_mhz:
            ram_detail += tr("dashboard.speed_suffix", speed=memory.speed_mhz)
        self.ram_card.set_value(
            f"{format_bytes(memory.used_bytes)} / {format_bytes(memory.total_bytes)}",
            ram_detail,
        )
        ram_color = (
            RISK_COLORS["keep"]
            if memory.usage_pct > 90
            else (RISK_COLORS["review"] if memory.usage_pct > 75 else accent_text())
        )
        self.ram_card.set_bar(memory.usage_pct / 100.0, ram_color)
        self.disks_card.update_disks(snapshot)
        self.os_card.detail.setText(
            tr(
                "dashboard.build_uptime",
                build=snapshot.os.build or tr("common.na"),
                uptime=format_uptime(snapshot.os.uptime_seconds),
            )
        )
        read_rate, write_rate = self._collector.disk_io_rates()
        disk_mbps = min(100.0, (read_rate + write_rate) / (1024 * 1024))
        self.sparkline.append(cpu.usage_pct, memory.usage_pct, disk_mbps)
        self.tile_uptime.set_value(format_uptime(snapshot.os.uptime_seconds))

    def _tick(self) -> None:
        if self._snapshot is None:
            return
        self._snapshot = self._collector.refresh_live(self._snapshot)
        self._update_live(self._snapshot)
        self._tick_count += 1
        if self._tick_count % 5 == 0:
            self._recompute_health()

    def _navigate(self, page: str) -> None:
        self.services.bus.publish(TOPIC_NAVIGATE, page)
