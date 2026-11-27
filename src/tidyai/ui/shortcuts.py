"""Keyboard shortcuts and remembering where the user left the window."""

from __future__ import annotations

from typing import TYPE_CHECKING

from loguru import logger
from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QGuiApplication, QKeySequence, QShortcut

if TYPE_CHECKING:
    from tidyai.ui.main_window import MainWindow

PAGE_ORDER = (
    "dashboard",
    "cleaner",
    "analyzer",
    "apps",
    "optimizer",
    "memory",
    "assistant",
    "history",
    "settings",
    "about",
)


def install_shortcuts(window: MainWindow) -> None:
    """``Ctrl+1…9`` and ``Ctrl+0`` switch pages, ``F5`` refreshes, ``Esc`` cancels."""
    for number, name in enumerate(PAGE_ORDER, start=1):
        shortcut = QShortcut(QKeySequence(f"Ctrl+{number % 10}"), window)
        shortcut.activated.connect(lambda page=name: window.show_page(page))
    for key, method in (("F5", "refresh_action"), ("Escape", "cancel_action")):
        shortcut = QShortcut(QKeySequence(key), window)
        shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
        shortcut.activated.connect(lambda name=method: run_on_current(window, name))


def run_on_current(window: MainWindow, method: str) -> None:
    action = getattr(window.stackedWidget.currentWidget(), method, None)
    if callable(action):
        action()


def encode_geometry(window: MainWindow) -> str:
    """``x,y,width,height,maximised`` of the window when not maximised."""
    maximised = window.isMaximized()
    area = window.normalGeometry() if maximised else window.geometry()
    return f"{area.x()},{area.y()},{area.width()},{area.height()},{int(maximised)}"


def restore_geometry(window: MainWindow, value: str) -> bool:
    """Apply a saved position if it is still on a connected screen."""
    try:
        x, y, width, height, maximised = (int(part) for part in value.split(","))
    except ValueError:
        return False
    area = QRect(x, y, width, height)
    # The title bar must be reachable, e.g. after a monitor was unplugged.
    grip = QRect(x + 40, y, max(1, width - 80), 40)
    if not any(screen.availableGeometry().intersects(grip) for screen in QGuiApplication.screens()):
        logger.debug("Saved window position is off screen")
        return False
    window.setGeometry(area)
    if maximised:
        window.showMaximized()
    return True
