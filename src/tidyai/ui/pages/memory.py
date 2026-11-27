"""Memory page: live usage, release regions, automation and the tray icon."""

from __future__ import annotations

from collections import deque
from collections.abc import Collection
from datetime import datetime

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget
from qfluentwidgets import (
    CheckBox,
    FluentIcon,
    IndeterminateProgressBar,
    MessageBox,
    PrimaryPushButton,
    PushButton,
    SpinBox,
    SwitchButton,
)

from tidyai.actions.autostart import Autostart
from tidyai.core.container import Services
from tidyai.core.i18n import tr
from tidyai.core.utils import format_bytes
from tidyai.system.memory import (
    DEFAULT_REGIONS,
    REGION_IDS,
    REGIONS,
    MemoryResult,
    MemoryStats,
    Region,
)
from tidyai.ui.colors import level_color
from tidyai.ui.memory_monitor import INTERVAL_MS, MemoryMonitor
from tidyai.ui.memory_text import describe
from tidyai.ui.theme import SPACE_L, SPACE_M, SPACE_S, color
from tidyai.ui.widgets.admin import AdminButton
from tidyai.ui.widgets.cards import Card, HeroCard, Label, Pill, StatTile, translated
from tidyai.ui.widgets.page import Page

MAX_WIDTH = 1440
#: Five minutes of readings.
HISTORY = 300_000 // INTERVAL_MS
#: Widths below which the page, then the region tiles, drop to one column.
TWO_COLUMNS = 1080
TWO_TILES = 560


class Gauge(QWidget):
    """A ring with the used percentage in the middle."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.percent = 0.0
        self.setFixedSize(148, 148)

    def set_percent(self, percent: float) -> None:
        value = max(0.0, min(100.0, percent))
        if abs(value - self.percent) >= 0.1:
            self.percent = value
            self.update()

    def paintEvent(self, event: object) -> None:  # noqa: ARG002 - Qt API
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(10, 10, self.width() - 20, self.height() - 20)
        pen = QPen(QColor(color("track")), 12)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.drawArc(rect, 0, 360 * 16)
        if self.percent > 0:
            pen.setColor(QColor(level_color(self.percent)))
            painter.setPen(pen)
            painter.drawArc(rect, 90 * 16, int(-360 * 16 * self.percent / 100))
        painter.setPen(QColor(color("text")))
        font = QFont(self.font())
        font.setPointSize(22)
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, f"{self.percent:.0f}%")
        painter.end()


class GaugeColumn(QWidget):
    def __init__(self, title_key: str) -> None:
        super().__init__()
        self.setObjectName("transparent")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.gauge = Gauge()
        layout.addWidget(self.gauge, 0, Qt.AlignmentFlag.AlignHCenter)
        title = Label(title_key, "strong", wrap=True)
        title.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(title)
        self.detail = Label(role="caption", text="—")
        self.detail.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(self.detail)
        layout.addStretch(1)

    def show_value(self, percent: float, used: int, total: int) -> None:
        self.gauge.set_percent(percent)
        self.detail.setText(tr("memory.of", used=format_bytes(used), total=format_bytes(total)))


class UsageChart(QWidget):
    """Physical (filled) and page file (dashed) usage over the last minutes."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.physical: deque[float] = deque(maxlen=HISTORY)
        self.page_file: deque[float] = deque(maxlen=HISTORY)
        self.setMinimumHeight(92)

    def append(self, physical: float, page_file: float) -> None:
        self.physical.append(max(0.0, min(100.0, physical)))
        self.page_file.append(max(0.0, min(100.0, page_file)))
        self.update()

    @staticmethod
    def _line(values: deque[float], area: QRectF) -> QPainterPath:
        step = area.width() / (HISTORY - 1)
        # New readings enter on the right.
        start = area.right() - step * (len(values) - 1)
        path = QPainterPath()
        for index, value in enumerate(values):
            point = QPointF(start + step * index, area.bottom() - area.height() * value / 100)
            if index:
                path.lineTo(point)
            else:
                path.moveTo(point)
        return path

    def paintEvent(self, event: object) -> None:  # noqa: ARG002 - Qt API
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        area = QRectF(self.rect()).adjusted(1, 4, -1, -2)
        painter.setPen(QPen(QColor(color("track")), 1))
        for share in (0.0, 0.5, 1.0):
            y = area.bottom() - area.height() * share
            painter.drawLine(QPointF(area.left(), y), QPointF(area.right(), y))
        if len(self.physical) > 1:
            accent = QColor(color("accent"))
            line = self._line(self.physical, area)
            fill = QPainterPath(line)
            first = line.elementAt(0).x
            fill.lineTo(QPointF(area.right(), area.bottom()))
            fill.lineTo(QPointF(first, area.bottom()))
            gradient = QLinearGradient(area.topLeft(), area.bottomLeft())
            top, bottom = QColor(accent), QColor(accent)
            top.setAlpha(110)
            bottom.setAlpha(8)
            gradient.setColorAt(0.0, top)
            gradient.setColorAt(1.0, bottom)
            painter.fillPath(fill, gradient)
            painter.strokePath(line, QPen(accent, 2))
            dashed = QPen(QColor(color("muted")), 1.5, Qt.PenStyle.DashLine)
            painter.strokePath(self._line(self.page_file, area), dashed)
        painter.end()


class RegionTile(Card):
    """One releasable area: checkbox, what it does and its tags."""

    def __init__(self, region: Region, elevated: bool) -> None:
        super().__init__(padding=12, name="inset")
        self.content.setSpacing(4)
        self.box = translated(CheckBox(), f"memory.region_{region.id}")
        self.content.addWidget(self.box)
        self.content.addWidget(Label(f"memory.region_{region.id}_hint", "caption", wrap=True))
        self.content.addStretch(1)
        wanted = []
        if region.needs_admin and not elevated:
            wanted.append(("memory.needs_admin", "neutral"))
        if region.freezes:
            wanted.append(("memory.may_freeze", "review"))
        if wanted:
            tags = QHBoxLayout()
            tags.setSpacing(6)
            for key, tone in wanted:
                pill = Pill(tr(key), tone)
                pill.setProperty("i18n", key)
                tags.addWidget(pill)
            tags.addStretch(1)
            self.content.addLayout(tags)


class MemoryPage(Page):
    def __init__(
        self,
        services: Services,
        monitor: MemoryMonitor,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__("memory.title", "memory.subtitle", max_width=MAX_WIDTH, parent=parent)
        self.services = services
        self.monitor = monitor
        self.autostart = Autostart(services.autostart_registry)  # type: ignore[arg-type]
        #: Set by the window: applies tray and hotkey settings.
        self.on_integration_changed = lambda: None
        self.on_to_tray = lambda: None
        self._loading = False
        self._freed = 0
        self._runs = 0
        self._last_run = ""
        self.region_boxes: dict[str, CheckBox] = {}
        self._build_ui()
        self._load()
        monitor.confirm = self.confirm_risky
        monitor.updated.connect(self.show_stats)
        monitor.cleaned.connect(self._on_cleaned)
        monitor.failed.connect(self._on_failed)

    # -- UI -----------------------------------------------------------------
    def _build_ui(self) -> None:
        self.tray_button = translated(PushButton(FluentIcon.MINIMIZE, ""), "memory.to_tray")
        self.tray_button.setMinimumHeight(36)
        self.tray_button.setToolTip(tr("memory.to_tray_hint"))
        # Looked up at click time: the window sets it after the page exists.
        self.tray_button.clicked.connect(lambda: self.on_to_tray())  # noqa: PLW0108
        self.add_header_action(self.tray_button)
        self.admin = AdminButton(self.services)
        self.add_header_action(self.admin)
        self.body.addWidget(self._build_hero())

        tiles = QHBoxLayout()
        tiles.setSpacing(SPACE_M)
        self.freed_tile = StatTile("memory.session_freed", FluentIcon.BROOM)
        self.runs_tile = StatTile("memory.session_runs", FluentIcon.SYNC)
        self.last_tile = StatTile("memory.last_run", FluentIcon.HISTORY)
        for tile in (self.freed_tile, self.runs_tile, self.last_tile):
            tiles.addWidget(tile, 1)
        self.body.addLayout(tiles)

        self._grid = QGridLayout()
        self._grid.setSpacing(SPACE_M)
        self._regions_card = self._build_regions()
        self._side = QWidget()
        self._side.setObjectName("transparent")
        side = QVBoxLayout(self._side)
        side.setContentsMargins(0, 0, 0, 0)
        side.setSpacing(SPACE_M)
        side.addWidget(self._build_automation())
        side.addWidget(self._build_background())
        side.addStretch(1)
        self._columns = 0
        self._tile_columns = 0
        self._arrange(MAX_WIDTH)
        self.body.addLayout(self._grid)
        self.body.addWidget(Label("memory.honest_note", "caption", wrap=True))
        self.body.addStretch(1)

    def _build_hero(self) -> HeroCard:
        hero = HeroCard(padding=24)
        top = QHBoxLayout()
        top.setSpacing(SPACE_L)
        self.physical = GaugeColumn("memory.physical")
        self.page_file = GaugeColumn("memory.pagefile")
        self.cache = GaugeColumn("memory.cache")
        self.cache.setToolTip(tr("memory.cache_hint"))
        for column in (self.physical, self.page_file, self.cache):
            top.addWidget(column, 2)

        action = QVBoxLayout()
        action.setSpacing(SPACE_S)
        action.addStretch(1)
        action.addWidget(Label("memory.free_now", "caption"))
        self.free_label = Label(role="display", text="—")
        action.addWidget(self.free_label)
        self.state_pill = Pill("", "safe")
        action.addWidget(self.state_pill)
        action.addSpacing(SPACE_S)
        self.clean_button = translated(PrimaryPushButton(FluentIcon.BROOM, ""), "memory.clean")
        self.clean_button.setMinimumSize(230, 44)
        self.clean_button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.clean_button.clicked.connect(self.clean_now)
        action.addWidget(self.clean_button)
        self.progress = IndeterminateProgressBar(start=False)
        self.progress.setVisible(False)
        action.addWidget(self.progress)
        self.result_label = Label("memory.not_yet", "caption", wrap=True)
        action.addWidget(self.result_label)
        action.addStretch(1)
        top.addLayout(action, 3)
        hero.content.addLayout(top)

        hero.content.addSpacing(SPACE_M)
        legend = QHBoxLayout()
        legend.setSpacing(SPACE_M)
        legend.addWidget(Label("memory.history", "overline"))
        legend.addStretch(1)
        self.physical_legend = Label(role="accent")
        self.page_legend = Label(role="caption")
        legend.addWidget(self.physical_legend)
        legend.addWidget(self.page_legend)
        hero.content.addLayout(legend)
        self.chart = UsageChart()
        hero.content.addWidget(self.chart)
        self._legend()
        return hero

    def _legend(self) -> None:
        self.physical_legend.setText(f"━ {tr('memory.legend_physical')}")
        self.page_legend.setText(f"┅ {tr('memory.legend_pagefile')}")

    def _build_regions(self) -> Card:
        card = Card(padding=20)
        header = QHBoxLayout()
        header.setSpacing(SPACE_S)
        header.addWidget(Label("memory.regions", "heading"), 1)
        for key, regions in (
            ("memory.preset_recommended", DEFAULT_REGIONS),
            ("memory.preset_all", REGION_IDS),
        ):
            button = translated(PushButton(), key)
            button.clicked.connect(lambda _=False, chosen=regions: self.apply_preset(chosen))
            header.addWidget(button)
        card.content.addLayout(header)
        card.content.addWidget(Label("memory.regions_hint", "caption", wrap=True))
        access = "memory.full_access" if self.monitor.elevated else "memory.limited"
        card.content.addWidget(Label(access, "accent", wrap=True))
        card.content.addSpacing(SPACE_S)
        self._tiles = QGridLayout()
        self._tiles.setSpacing(SPACE_S)
        self.region_tiles: list[RegionTile] = []
        for region in REGIONS:
            tile = RegionTile(region, self.monitor.elevated)
            tile.box.toggled.connect(lambda _checked: self._save())
            self.region_boxes[region.id] = tile.box
            self.region_tiles.append(tile)
        card.content.addLayout(self._tiles)
        card.content.addStretch(1)
        return card

    def _switch_row(
        self, card: Card, key: str, hint: str = "", extra: QWidget | None = None
    ) -> SwitchButton:
        line = QHBoxLayout()
        line.setSpacing(SPACE_S)
        texts = QVBoxLayout()
        texts.setSpacing(1)
        texts.addWidget(Label(key, "body", wrap=True))
        if hint:
            texts.addWidget(Label(hint, "caption", wrap=True))
        line.addLayout(texts, 1)
        if extra is not None:
            line.addWidget(extra, 0, Qt.AlignmentFlag.AlignVCenter)
        switch = SwitchButton()
        switch.setOnText("")
        switch.setOffText("")
        line.addWidget(switch, 0, Qt.AlignmentFlag.AlignVCenter)
        card.content.addLayout(line)
        return switch

    def _spin(self, low: int, high: int) -> SpinBox:
        spin = SpinBox()
        spin.setRange(low, high)
        spin.setFixedWidth(140)
        spin.valueChanged.connect(lambda _value: self._save())
        return spin

    def _build_automation(self) -> Card:
        card = Card(padding=20)
        card.content.setSpacing(12)
        card.content.addWidget(Label("memory.automation", "heading"))
        self.threshold_spin = self._spin(50, 99)
        self.threshold_spin.setSuffix(" %")
        self.threshold_switch = self._switch_row(
            card, "memory.auto_threshold", "memory.auto_threshold_hint", self.threshold_spin
        )
        self.interval_spin = self._spin(5, 720)
        self.interval_switch = self._switch_row(
            card, "memory.auto_interval", extra=self.interval_spin
        )
        self.auto_warning = Label(role="accent", wrap=True)
        card.content.addWidget(self.auto_warning)
        card.content.addSpacing(SPACE_S)
        card.content.addWidget(Label("memory.safety", "heading"))
        self.confirm_switch = self._switch_row(
            card, "memory.confirm_risky", "memory.confirm_risky_hint"
        )
        self.risky_switch = self._switch_row(card, "memory.auto_risky", "memory.auto_risky_hint")
        for switch in (
            self.threshold_switch,
            self.interval_switch,
            self.confirm_switch,
            self.risky_switch,
        ):
            switch.checkedChanged.connect(lambda _checked: self._save())
        return card

    def _build_background(self) -> Card:
        card = Card(padding=20)
        card.content.setSpacing(12)
        card.content.addWidget(Label("memory.background", "heading"))
        self.tray_switch = self._switch_row(card, "memory.tray_icon", "memory.tray_icon_hint")
        self.close_switch = self._switch_row(card, "memory.close_to_tray")
        self.minimize_switch = self._switch_row(card, "memory.minimize_to_tray")
        self.notify_switch = self._switch_row(card, "memory.notify")
        self.hotkey_switch = self._switch_row(card, "memory.hotkey")
        self.autostart_switch = self._switch_row(card, "memory.autostart", "memory.autostart_hint")
        self.elevated_switch = self._switch_row(
            card, "memory.start_elevated", "memory.start_elevated_hint"
        )
        for switch in (
            self.tray_switch,
            self.close_switch,
            self.minimize_switch,
            self.elevated_switch,
            self.notify_switch,
            self.hotkey_switch,
        ):
            switch.checkedChanged.connect(lambda _checked: self._save())
        self.autostart_switch.checkedChanged.connect(self.set_autostart)
        return card

    def _arrange(self, width: int) -> None:
        columns = 2 if width >= TWO_COLUMNS else 1
        if columns != self._columns:
            self._columns = columns
            while self._grid.count():
                self._grid.takeAt(0)
            self._grid.addWidget(self._regions_card, 0, 0)
            self._grid.addWidget(self._side, 0 if columns == 2 else 1, columns - 1)
            self._grid.setColumnStretch(0, 3)
            self._grid.setColumnStretch(1, 2 if columns == 2 else 0)
        card_width = width * 3 // 5 if columns == 2 else width
        tiles = 2 if card_width >= TWO_TILES else 1
        if tiles != self._tile_columns:
            self._tile_columns = tiles
            while self._tiles.count():
                self._tiles.takeAt(0)
            for index, tile in enumerate(self.region_tiles):
                self._tiles.addWidget(tile, index // tiles, index % tiles)
            for column in range(2):
                self._tiles.setColumnStretch(column, 1 if column < tiles else 0)

    def resizeEvent(self, event: object) -> None:
        super().resizeEvent(event)  # type: ignore[arg-type]
        self._arrange(min(self.width(), MAX_WIDTH))

    # -- settings -------------------------------------------------------------
    def _load(self) -> None:
        self._loading = True
        config = self.services.config.memory
        for region_id, box in self.region_boxes.items():
            box.setChecked(region_id in config.regions)
        self.threshold_switch.setChecked(config.auto_threshold)
        self.threshold_spin.setValue(config.threshold_percent)
        self.interval_switch.setChecked(config.auto_interval)
        self.interval_spin.setValue(config.interval_minutes)
        self.interval_spin.setSuffix(f" {tr('memory.minutes')}")
        self.confirm_switch.setChecked(config.confirm_risky)
        self.risky_switch.setChecked(config.auto_risky)
        self.tray_switch.setChecked(config.tray_icon)
        self.close_switch.setChecked(config.close_to_tray)
        self.minimize_switch.setChecked(config.minimize_to_tray)
        self.elevated_switch.setChecked(config.start_elevated)
        self.notify_switch.setChecked(config.notify)
        self.hotkey_switch.setChecked(config.hotkey)
        self.autostart_switch.setChecked(self.autostart.enabled())
        self._loading = False
        self._update_enabled()
        self._update_tiles()

    def _save(self) -> None:
        if self._loading:
            return
        config = self.services.config.memory
        config.regions = [
            region_id for region_id, box in self.region_boxes.items() if box.isChecked()
        ]
        config.auto_threshold = self.threshold_switch.isChecked()
        config.threshold_percent = int(self.threshold_spin.value())
        config.auto_interval = self.interval_switch.isChecked()
        config.interval_minutes = int(self.interval_spin.value())
        config.confirm_risky = self.confirm_switch.isChecked()
        config.auto_risky = self.risky_switch.isChecked()
        config.tray_icon = self.tray_switch.isChecked()
        config.close_to_tray = self.close_switch.isChecked()
        config.minimize_to_tray = self.minimize_switch.isChecked()
        config.start_elevated = self.elevated_switch.isChecked()
        config.notify = self.notify_switch.isChecked()
        config.hotkey = self.hotkey_switch.isChecked()
        self.services.save()
        self._update_enabled()
        self.on_integration_changed()

    def apply_preset(self, regions: Collection[str]) -> None:
        self._loading = True
        for region_id, box in self.region_boxes.items():
            box.setChecked(region_id in regions)
        self._loading = False
        self._save()

    def _update_enabled(self) -> None:
        self.threshold_spin.setEnabled(self.threshold_switch.isChecked())
        self.interval_spin.setEnabled(self.interval_switch.isChecked())
        warning = self.automation_warning()
        self.auto_warning.setText(warning)
        self.auto_warning.setVisible(bool(warning))
        self.clean_button.setEnabled(
            not self.monitor.busy and bool(self.services.config.memory.regions)
        )

    def automation_warning(self) -> str:
        """Why an automatic run would leave the system cache alone."""
        config = self.services.config.memory
        if not (config.auto_threshold or config.auto_interval):
            return ""
        notes = []
        if not self.monitor.elevated:
            notes.append(tr("memory.auto_needs_admin"))
        if "system_cache" not in config.regions:
            notes.append(tr("memory.auto_no_cache"))
        return " ".join(notes)

    def set_autostart(self, enabled: bool) -> None:
        if self._loading:
            return
        try:
            self.autostart.set(enabled)
        except OSError as exc:
            self.info("error", str(exc))
        else:
            self.services.db.add_audit("memory", "autostart", "TidyAI", f"enabled={enabled}")
        self._loading = True
        self.autostart_switch.setChecked(self.autostart.enabled())
        self._loading = False

    # -- cleaning -------------------------------------------------------------
    def show_stats(self, stats: object) -> None:
        if not isinstance(stats, MemoryStats):
            return
        self.chart.append(stats.percent, stats.page_percent)
        self._show_figures(stats)

    def _show_figures(self, stats: MemoryStats) -> None:
        self.physical.show_value(stats.percent, stats.used, stats.total)
        self.page_file.show_value(stats.page_percent, stats.page_used, stats.page_total)
        if not stats.page_total:
            self.page_file.detail.setText(tr("memory.no_pagefile"))
        self.cache.show_value(stats.cache_percent, stats.cache_used, stats.cache_total)
        self.free_label.setText(format_bytes(stats.free))
        state, tone = "ok", "safe"
        if stats.percent >= 90:
            state, tone = "full", "keep"
        elif stats.percent >= 70:
            state, tone = "busy", "review"
        self.state_pill.setText(tr(f"memory.state_{state}"))
        if self.state_pill.property("risk") != tone:
            self.state_pill.setProperty("risk", tone)
            self.state_pill.style().unpolish(self.state_pill)
            self.state_pill.style().polish(self.state_pill)

    def _update_tiles(self) -> None:
        self.freed_tile.set_value(format_bytes(self._freed))
        self.runs_tile.set_value(str(self._runs))
        self.last_tile.set_value(self._last_run or "—")

    def confirm_risky(self, regions: list[str]) -> bool:
        window = self.window()
        show = getattr(window, "bring_to_front", None)
        if callable(show):
            show()
        names = ", ".join(tr(f"memory.region_{region}") for region in regions)
        box = MessageBox(tr("memory.confirm_title"), tr("memory.confirm_text", names=names), window)
        return bool(box.exec())

    def clean_now(self) -> None:
        # The result arrives through a signal, so the order here is safe.
        if not self.monitor.clean():
            return
        self.clean_button.setEnabled(False)
        self.progress.setVisible(True)
        self.progress.start()
        self._show_result(tr("memory.cleaning"))

    def refresh_action(self) -> None:
        self.clean_now()

    def _show_result(self, text: str) -> None:
        # From here on this is a result, not a translatable placeholder.
        self.result_label.setProperty("i18n", "")
        self.result_label.setText(text)

    def _stop_progress(self) -> None:
        self.progress.stop()
        self.progress.setVisible(False)
        self._update_enabled()

    def _on_cleaned(self, result: object, automatic: bool) -> None:
        self._stop_progress()
        if not isinstance(result, MemoryResult):
            return
        if result.done:
            self._runs += 1
            self._freed += result.freed
            self._last_run = datetime.now().strftime("%H:%M")
            self._update_tiles()
        text = describe(result)
        self._show_result(text)
        if not automatic and self.isVisible():
            self.info("success" if result.done else "warning", text)

    def _on_failed(self, message: str) -> None:
        self._stop_progress()
        self._show_result(message)

    def on_shown(self) -> None:
        self._show_figures(self.monitor.stats)

    def retranslate(self) -> None:
        super().retranslate()
        self.interval_spin.setSuffix(f" {tr('memory.minutes')}")
        self._legend()
        self._update_enabled()
        self.cache.setToolTip(tr("memory.cache_hint"))
        self._show_figures(self.monitor.stats)
        if self.monitor.last_result is not None:
            self._show_result(describe(self.monitor.last_result))
