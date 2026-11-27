"""The small memory window and tray icon of the tray-only mode.

Plain Qt widgets on purpose: the component library of the main window would
cost more memory than everything here together.
"""

from __future__ import annotations

import os
from collections.abc import Callable

from PySide6.QtCore import QObject, Qt, QTimer
from PySide6.QtGui import QCloseEvent, QCursor, QGuiApplication
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from tidyai.core.container import Services
from tidyai.core.i18n import tr
from tidyai.core.process import spawn_self
from tidyai.core.utils import format_bytes
from tidyai.system.memory import MemoryResult, MemoryStats, WindowsMemory
from tidyai.ui.colors import level_color
from tidyai.ui.memory_monitor import MemoryMonitor
from tidyai.ui.memory_text import describe
from tidyai.ui.tray import GlobalHotkey, MemoryTray

_STYLE = """
QWidget#panel { background: #161B23; }
QLabel { color: #EDF1F7; font-size: 13px; }
QLabel#title { font-size: 14px; font-weight: 600; }
QLabel#percent { font-size: 14px; font-weight: 700; }
QLabel#detail { color: #93A0B4; font-size: 12px; }
QPushButton { background: #252D39; color: #EDF1F7; border: 1px solid #35404F;
    border-radius: 7px; padding: 8px 14px; }
QPushButton:hover { border-color: #5B8DEF; }
QPushButton:disabled { color: #6B7688; }
QPushButton#primary { background: #3B82F6; border-color: #3B82F6; font-weight: 600; }
QProgressBar { background: #262E3A; border: none; border-radius: 3px; max-height: 6px; }
"""


def trim_own_memory() -> None:
    """Hand idle pages of this process back to Windows."""
    if os.name == "nt":
        WindowsMemory().trim_processes([os.getpid()])


class Meter(QWidget):
    def __init__(self, title_key: str) -> None:
        super().__init__()
        self.title_key = title_key
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        head = QHBoxLayout()
        self.title = QLabel(tr(title_key))
        self.title.setObjectName("title")
        self.percent = QLabel("—")
        self.percent.setObjectName("percent")
        head.addWidget(self.title)
        head.addStretch(1)
        head.addWidget(self.percent)
        layout.addLayout(head)
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        layout.addWidget(self.bar)
        self.detail = QLabel()
        self.detail.setObjectName("detail")
        layout.addWidget(self.detail)

    def show_value(self, percent: float, used: int, total: int) -> None:
        fill = level_color(percent)
        self.percent.setText(f"{percent:.1f}%")
        self.percent.setStyleSheet(f"color: {fill};")
        self.bar.setValue(round(percent * 10))
        self.bar.setStyleSheet(f"QProgressBar::chunk {{ background: {fill}; border-radius: 3px; }}")
        self.detail.setText(
            tr(
                "memory.mini_detail",
                used=format_bytes(used),
                free=format_bytes(max(0, total - used)),
                total=format_bytes(total),
            )
        )


class MiniPanel(QWidget):
    """What Mem Reduct shows: three meters and one button."""

    def __init__(self, on_clean: Callable[[], object], on_open: Callable[[], object]) -> None:
        super().__init__(None, Qt.WindowType.Window | Qt.WindowType.WindowCloseButtonHint)
        self.setObjectName("panel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setStyleSheet(_STYLE)
        self.setWindowTitle(tr("memory.mini_title"))
        self.setFixedWidth(340)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(12)
        self.physical = Meter("memory.physical")
        self.page_file = Meter("memory.pagefile")
        self.cache = Meter("memory.cache")
        for meter in (self.physical, self.page_file, self.cache):
            layout.addWidget(meter)
        self.clean_button = QPushButton(tr("memory.clean"))
        self.clean_button.setObjectName("primary")
        self.clean_button.clicked.connect(lambda: on_clean())  # noqa: PLW0108
        layout.addWidget(self.clean_button)
        self.open_button = QPushButton(tr("memory.tray_open"))
        # ``clicked`` passes a flag the callback must not receive.
        self.open_button.clicked.connect(lambda: on_open())  # noqa: PLW0108
        layout.addWidget(self.open_button)
        self.result = QLabel()
        self.result.setObjectName("detail")
        self.result.setWordWrap(True)
        layout.addWidget(self.result)

    def show_stats(self, stats: MemoryStats) -> None:
        self.physical.show_value(stats.percent, stats.used, stats.total)
        self.page_file.show_value(stats.page_percent, stats.page_used, stats.page_total)
        self.cache.show_value(stats.cache_percent, stats.cache_used, stats.cache_total)

    def popup(self) -> None:
        """Show next to the notification area of the screen under the cursor."""
        screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        self.adjustSize()
        if screen is not None:
            area = screen.availableGeometry()
            self.move(area.right() - self.width() - 12, area.bottom() - self.height() - 12)
        self.show()
        self.raise_()
        self.activateWindow()

    def closeEvent(self, event: QCloseEvent) -> None:
        event.ignore()
        self.hide()
        QTimer.singleShot(500, trim_own_memory)


class MiniTray(QObject):
    def __init__(
        self,
        services: Services,
        *,
        quit_app: Callable[[], object],
        release: Callable[[], object] = lambda: None,
    ) -> None:
        super().__init__()
        self.services = services
        self._quit = quit_app
        self._release = release
        self.monitor = MemoryMonitor(services, self)
        self.monitor.confirm = self.confirm_risky
        self.panel: MiniPanel | None = None
        self.tray = MemoryTray(
            on_open=self.open_full,
            on_clean=self.monitor.clean,
            on_exit=self.exit,
            on_activate=self.show_panel,
            parent=self,
        )
        self.hotkey = GlobalHotkey(lambda: self.monitor.clean("hotkey"))
        self.monitor.updated.connect(self._on_stats)
        self.monitor.cleaned.connect(self._on_cleaned)
        self.monitor.failed.connect(self._on_failed)

    def start(self) -> None:
        self.tray.show()
        self.monitor.start()
        self.hotkey.set_enabled(self.services.config.memory.hotkey)
        # Start-up leaves many pages that are never needed again.
        QTimer.singleShot(1500, self, trim_own_memory)

    def show_panel(self) -> None:
        if self.panel is None:
            self.panel = MiniPanel(self.monitor.clean, self.open_full)
        self.panel.show_stats(self.monitor.stats)
        self.panel.popup()

    def _on_stats(self, stats: object) -> None:
        if not isinstance(stats, MemoryStats):
            return
        self.tray.show_stats(stats)
        if self.panel is not None and self.panel.isVisible():
            self.panel.show_stats(stats)
            self.panel.clean_button.setEnabled(not self.monitor.busy)

    def _on_cleaned(self, result: object, automatic: bool) -> None:
        if not isinstance(result, MemoryResult):
            return
        text = describe(result)
        visible = self.panel is not None and self.panel.isVisible()
        if self.panel is not None:
            self.panel.result.setText(text)
            self.panel.clean_button.setEnabled(True)
        if self.services.config.memory.notify and (automatic or not visible):
            self.tray.showMessage("TidyAI", text)
        QTimer.singleShot(1000, self, trim_own_memory)

    def _on_failed(self, message: str) -> None:
        if self.panel is not None:
            self.panel.result.setText(message)
            self.panel.clean_button.setEnabled(True)

    def confirm_risky(self, regions: list[str]) -> bool:
        names = ", ".join(tr(f"memory.region_{region}") for region in regions)
        answer = QMessageBox.question(
            self.panel, tr("memory.confirm_title"), tr("memory.confirm_text", names=names)
        )
        return bool(answer == QMessageBox.StandardButton.Yes)

    def _stop(self) -> None:
        self.monitor.timer.stop()
        self.hotkey.set_enabled(False)
        self.tray.hide()
        if self.panel is not None:
            self.panel.hide()

    def open_full(self) -> None:
        """Replace this small process with the whole program."""
        if self.monitor.busy:
            return
        switch = self.services.switcher or spawn_self
        # The new copy needs the hotkey and the lock this one holds.
        self.hotkey.set_enabled(False)
        if not switch([]):
            self.hotkey.set_enabled(self.services.config.memory.hotkey)
            self.tray.showMessage("TidyAI", tr("memory.switch_failed"))
            return
        self._stop()
        self._release()
        self._quit()

    def exit(self) -> None:
        self._stop()
        self._quit()
