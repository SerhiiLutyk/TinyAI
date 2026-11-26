"""Memory page: live usage, release regions, automation and the tray icon."""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    CheckBox,
    FluentIcon,
    IndeterminateProgressBar,
    PrimaryPushButton,
    SpinBox,
    SwitchButton,
)

from tidyai.actions.autostart import Autostart
from tidyai.core.container import Services
from tidyai.core.i18n import tr
from tidyai.core.utils import format_bytes
from tidyai.system.memory import REGIONS, MemoryResult, MemoryStats
from tidyai.ui.memory_monitor import MemoryMonitor
from tidyai.ui.theme import SPACE_M, SPACE_S, color
from tidyai.ui.tray import level_color
from tidyai.ui.widgets.admin import AdminButton
from tidyai.ui.widgets.cards import Card, HeroCard, Label, Pill, translated
from tidyai.ui.widgets.page import Page


class Gauge(QWidget):
    """A ring with the used percentage in the middle."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.percent = 0.0
        self.setFixedSize(150, 150)

    def set_percent(self, percent: float) -> None:
        value = max(0.0, min(100.0, percent))
        if abs(value - self.percent) >= 0.1:
            self.percent = value
            self.update()

    def paintEvent(self, event: object) -> None:  # noqa: ARG002 - Qt API
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(10, 10, self.width() - 20, self.height() - 20)
        painter.setPen(
            QPen(QColor(color("track")), 12, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        )
        painter.drawArc(rect, 0, 360 * 16)
        if self.percent > 0:
            painter.setPen(
                QPen(
                    QColor(level_color(self.percent)),
                    12,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                )
            )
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
        title = Label(title_key, "strong")
        title.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(title)
        self.detail = Label(role="caption", text="—")
        self.detail.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(self.detail)

    def show_value(self, percent: float, used: int, total: int) -> None:
        self.gauge.set_percent(percent)
        self.detail.setText(tr("memory.of", used=format_bytes(used), total=format_bytes(total)))


class MemoryPage(Page):
    def __init__(
        self,
        services: Services,
        monitor: MemoryMonitor,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__("memory.title", "memory.subtitle", max_width=1180, parent=parent)
        self.services = services
        self.monitor = monitor
        self.autostart = Autostart(services.autostart_registry)  # type: ignore[arg-type]
        #: Set by the window: applies tray and hotkey settings.
        self.on_integration_changed = lambda: None
        self._loading = False
        self.region_boxes: dict[str, CheckBox] = {}
        self._build_ui()
        self._load()
        monitor.updated.connect(self.show_stats)
        monitor.cleaned.connect(self._on_cleaned)
        monitor.failed.connect(self._on_failed)

    # -- UI -----------------------------------------------------------------
    def _build_ui(self) -> None:
        self.admin = AdminButton(self.services)
        self.add_header_action(self.admin)

        hero = HeroCard(padding=24)
        gauges = QHBoxLayout()
        gauges.setSpacing(SPACE_M)
        self.physical = GaugeColumn("memory.physical")
        self.commit = GaugeColumn("memory.commit")
        self.cache = GaugeColumn("memory.cache")
        for column in (self.physical, self.commit, self.cache):
            gauges.addWidget(column, 1)
        hero.content.addLayout(gauges)
        hero.content.addSpacing(SPACE_S)
        self.progress = IndeterminateProgressBar(start=False)
        self.progress.setVisible(False)
        hero.content.addWidget(self.progress)
        row = QHBoxLayout()
        self.result_label = Label(role="muted", wrap=True)
        row.addWidget(self.result_label, 1)
        self.clean_button = translated(PrimaryPushButton(FluentIcon.BROOM, ""), "memory.clean")
        self.clean_button.setMinimumSize(220, 42)
        self.clean_button.clicked.connect(self.clean_now)
        row.addWidget(self.clean_button)
        hero.content.addLayout(row)
        self.body.addWidget(hero)

        self._grid = QGridLayout()
        self._grid.setSpacing(SPACE_M)
        self._regions_card = self._build_regions()
        self._options_card = self._build_options()
        self._columns = 0
        self._arrange(2)
        self.body.addLayout(self._grid)
        self.body.addWidget(Label("memory.honest_note", "caption", wrap=True))
        self.body.addStretch(1)

    def _build_regions(self) -> Card:
        card = Card(padding=20)
        card.content.addWidget(Label("memory.regions", "heading"))
        card.content.addWidget(Label("memory.regions_hint", "caption", wrap=True))
        for region in REGIONS:
            line = QHBoxLayout()
            box = translated(CheckBox(), f"memory.region_{region.id}")
            box.toggled.connect(lambda _checked: self._save())
            line.addWidget(box, 1)
            if region.needs_admin and not self.monitor.elevated:
                line.addWidget(Pill("UAC"))
            card.content.addLayout(line)
            card.content.addWidget(Label(f"memory.region_{region.id}_hint", "caption", wrap=True))
            self.region_boxes[region.id] = box
        card.content.addStretch(1)
        return card

    def _switch_row(self, card: Card, key: str, hint: str = "") -> SwitchButton:
        line = QHBoxLayout()
        texts = QVBoxLayout()
        texts.setSpacing(1)
        texts.addWidget(Label(key, "body", wrap=True))
        if hint:
            texts.addWidget(Label(hint, "caption", wrap=True))
        line.addLayout(texts, 1)
        switch = SwitchButton()
        switch.setOnText("")
        switch.setOffText("")
        switch.checkedChanged.connect(lambda _checked: self._save())
        line.addWidget(switch, 0, Qt.AlignmentFlag.AlignVCenter)
        card.content.addLayout(line)
        return switch

    def _build_options(self) -> Card:
        card = Card(padding=20)
        card.content.addWidget(Label("memory.automation", "heading"))
        self.threshold_switch = self._switch_row(card, "memory.auto_threshold")
        self.threshold_spin = SpinBox()
        self.threshold_spin.setRange(50, 99)
        self.threshold_spin.setSuffix(" %")
        self.threshold_spin.setMinimumWidth(140)
        self.threshold_spin.valueChanged.connect(lambda _value: self._save())
        card.content.addWidget(self.threshold_spin, 0, Qt.AlignmentFlag.AlignLeft)
        self.interval_switch = self._switch_row(card, "memory.auto_interval")
        self.interval_spin = SpinBox()
        self.interval_spin.setRange(5, 720)
        self.interval_spin.setMinimumWidth(140)
        self.interval_spin.valueChanged.connect(lambda _value: self._save())
        card.content.addWidget(self.interval_spin, 0, Qt.AlignmentFlag.AlignLeft)
        card.content.addSpacing(SPACE_S)
        card.content.addWidget(Label("memory.background", "heading"))
        self.tray_switch = self._switch_row(card, "memory.tray_icon", "memory.tray_icon_hint")
        self.close_switch = self._switch_row(card, "memory.close_to_tray")
        self.notify_switch = self._switch_row(card, "memory.notify")
        self.hotkey_switch = self._switch_row(card, "memory.hotkey")
        self.autostart_switch = SwitchButton()
        self.autostart_switch.setOnText("")
        self.autostart_switch.setOffText("")
        line = QHBoxLayout()
        texts = QVBoxLayout()
        texts.setSpacing(1)
        texts.addWidget(Label("memory.autostart", "body", wrap=True))
        texts.addWidget(Label("memory.autostart_hint", "caption", wrap=True))
        line.addLayout(texts, 1)
        line.addWidget(self.autostart_switch, 0, Qt.AlignmentFlag.AlignVCenter)
        card.content.addLayout(line)
        self.autostart_switch.checkedChanged.connect(self.set_autostart)
        card.content.addStretch(1)
        return card

    def _arrange(self, columns: int) -> None:
        if columns == self._columns:
            return
        self._columns = columns
        while self._grid.count():
            self._grid.takeAt(0)
        for index, card in enumerate((self._regions_card, self._options_card)):
            self._grid.addWidget(card, index // columns, index % columns)
        for column in range(2):
            self._grid.setColumnStretch(column, 1 if column < columns else 0)

    def resizeEvent(self, event: object) -> None:
        super().resizeEvent(event)  # type: ignore[arg-type]
        self._arrange(1 if self.width() < 860 else 2)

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
        self.tray_switch.setChecked(config.tray_icon)
        self.close_switch.setChecked(config.close_to_tray)
        self.notify_switch.setChecked(config.notify)
        self.hotkey_switch.setChecked(config.hotkey)
        self.autostart_switch.setChecked(self.autostart.enabled())
        self._loading = False
        self._update_enabled()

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
        config.tray_icon = self.tray_switch.isChecked()
        config.close_to_tray = self.close_switch.isChecked()
        config.notify = self.notify_switch.isChecked()
        config.hotkey = self.hotkey_switch.isChecked()
        self.services.save()
        self._update_enabled()
        self.on_integration_changed()

    def _update_enabled(self) -> None:
        self.threshold_spin.setEnabled(self.threshold_switch.isChecked())
        self.interval_spin.setEnabled(self.interval_switch.isChecked())
        # Closing into an icon that does not exist would lose the window.
        self.close_switch.setEnabled(self.tray_switch.isChecked())
        self.clean_button.setEnabled(
            not self.monitor.busy and bool(self.services.config.memory.regions)
        )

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
        if self.autostart.enabled() and not self.tray_switch.isChecked():
            self.tray_switch.setChecked(True)

    # -- cleaning -------------------------------------------------------------
    def show_stats(self, stats: object) -> None:
        if not isinstance(stats, MemoryStats):
            return
        self.physical.show_value(stats.percent, stats.used, stats.total)
        self.commit.show_value(stats.commit_percent, stats.commit_used, stats.commit_total)
        self.cache.show_value(stats.cache_percent, stats.cache, stats.total)

    def clean_now(self) -> None:
        if self.monitor.busy:
            return
        self.clean_button.setEnabled(False)
        self.progress.setVisible(True)
        self.progress.start()
        self.result_label.setText(tr("memory.cleaning"))
        self.monitor.clean()

    def refresh_action(self) -> None:
        self.clean_now()

    def _stop_progress(self) -> None:
        self.progress.stop()
        self.progress.setVisible(False)
        self._update_enabled()

    def describe(self, result: MemoryResult) -> str:
        if not result.done:
            return tr("memory.nothing_done")
        text = tr(
            "memory.result",
            size=format_bytes(result.freed),
            before=f"{result.before.percent:.0f}",
            after=f"{result.after.percent:.0f}",
        )
        if result.skipped:
            text += " " + tr("memory.skipped", count=len(result.skipped))
        if result.failed:
            names = ", ".join(tr(f"memory.region_{region}") for region, _ in result.failed)
            text += " " + tr("memory.failed_regions", names=names)
        return text

    def _on_cleaned(self, result: object, automatic: bool) -> None:
        self._stop_progress()
        if not isinstance(result, MemoryResult):
            return
        text = self.describe(result)
        self.result_label.setText(text)
        if not automatic and self.isVisible():
            self.info("success" if result.done else "warning", text)

    def _on_failed(self, message: str) -> None:
        self._stop_progress()
        self.result_label.setText(message)

    def on_shown(self) -> None:
        self.show_stats(self.monitor.stats)

    def retranslate(self) -> None:
        super().retranslate()
        self.interval_spin.setSuffix(f" {tr('memory.minutes')}")
        self.show_stats(self.monitor.stats)
        if self.monitor.last_result is not None:
            self.result_label.setText(self.describe(self.monitor.last_result))
