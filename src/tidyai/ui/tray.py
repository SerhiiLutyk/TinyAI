"""Notification-area icon showing memory use, and the optional global hotkey."""

from __future__ import annotations

import ctypes
import sys
from collections.abc import Callable
from ctypes import wintypes

from PySide6.QtCore import QAbstractNativeEventFilter, QByteArray, QCoreApplication, QRectF, Qt
from PySide6.QtGui import QAction, QColor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from tidyai.core.i18n import tr
from tidyai.core.utils import format_bytes
from tidyai.system.memory import MemoryStats
from tidyai.ui.colors import level_color

_WM_HOTKEY = 0x0312
_MOD_ALT = 0x0001
_MOD_CONTROL = 0x0002
_MOD_NOREPEAT = 0x4000
_HOTKEY_ID = 0x7A1D
HOTKEY_TEXT = "Ctrl+Alt+M"


def percent_icon(percent: float) -> QIcon:
    """The used memory in percent on a coloured square."""
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(level_color(percent)))
    painter.drawRoundedRect(QRectF(0, 0, 64, 64), 14, 14)
    font = QFont("Segoe UI")
    font.setBold(True)
    font.setPixelSize(40 if percent < 99.5 else 30)
    painter.setFont(font)
    painter.setPen(QColor("#FFFFFF"))
    painter.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, f"{percent:.0f}")
    painter.end()
    return QIcon(pixmap)


class MemoryTray(QSystemTrayIcon):
    def __init__(
        self,
        *,
        on_open: Callable[[], object],
        on_clean: Callable[[], object],
        on_exit: Callable[[], object],
        on_activate: Callable[[], object] | None = None,
        parent: object = None,
    ) -> None:
        super().__init__(parent)  # type: ignore[arg-type]
        self._on_open = on_open
        self._on_clean = on_clean
        self._on_exit = on_exit
        #: What a click on the icon does; by default the same as "open".
        self._on_activate = on_activate or on_open
        self._shown_percent = -1
        self.menu = QMenu()
        self.clean_action = QAction(self.menu)
        self.clean_action.triggered.connect(self._clean)
        self.open_action = QAction(self.menu)
        self.open_action.triggered.connect(self._open)
        self.exit_action = QAction(self.menu)
        self.exit_action.triggered.connect(self._exit)
        self.menu.addAction(self.clean_action)
        self.menu.addAction(self.open_action)
        self.menu.addSeparator()
        self.menu.addAction(self.exit_action)
        self.setContextMenu(self.menu)
        self.activated.connect(self._activated)
        self.retranslate()
        self.show_stats(MemoryStats())

    def _open(self) -> None:
        self._on_open()

    def _clean(self) -> None:
        self._on_clean()

    def _exit(self) -> None:
        self._on_exit()

    def _activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self._on_activate()

    def show_stats(self, stats: MemoryStats) -> None:
        percent = round(stats.percent)
        # Redrawing the icon only when the number changes keeps this free.
        if percent != self._shown_percent:
            self._shown_percent = percent
            self.setIcon(percent_icon(stats.percent))
        self.setToolTip(
            tr(
                "memory.tooltip",
                percent=percent,
                used=format_bytes(stats.used),
                total=format_bytes(stats.total),
            )
        )

    def retranslate(self) -> None:
        self.clean_action.setText(tr("memory.clean"))
        self.open_action.setText(tr("memory.tray_open"))
        self.exit_action.setText(tr("memory.tray_exit"))


class GlobalHotkey(QAbstractNativeEventFilter):
    """``Ctrl+Alt+M`` from any application, while TidyAI runs."""

    def __init__(self, callback: Callable[[], None]) -> None:
        super().__init__()
        self._callback = callback
        self.registered = False

    def set_enabled(self, enabled: bool) -> bool:
        """``False`` when another program already owns the combination."""
        if sys.platform != "win32":  # pragma: no cover - Windows only
            return False
        user32 = ctypes.windll.user32
        application = QCoreApplication.instance()
        if enabled and not self.registered and application is not None:
            modifiers = _MOD_CONTROL | _MOD_ALT | _MOD_NOREPEAT
            if not user32.RegisterHotKey(None, _HOTKEY_ID, modifiers, ord("M")):
                return False
            application.installNativeEventFilter(self)
            self.registered = True
        elif not enabled and self.registered:
            user32.UnregisterHotKey(None, _HOTKEY_ID)
            if application is not None:
                application.removeNativeEventFilter(self)
            self.registered = False
        return True

    def nativeEventFilter(self, event_type: QByteArray | bytes, message: int) -> object:
        if bytes(event_type) == b"windows_generic_MSG" and self.registered:
            native = wintypes.MSG.from_address(int(message))
            if native.message == _WM_HOTKEY and native.wParam == _HOTKEY_ID:
                self._callback()
                return True, 0
        return False, 0
