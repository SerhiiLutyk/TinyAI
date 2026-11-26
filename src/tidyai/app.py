"""Application bootstrap: logging, single instance, theme, splash and window."""

from __future__ import annotations

import faulthandler
import os
import sys
import time
from contextlib import suppress
from pathlib import Path

import psutil
from loguru import logger
from PySide6.QtCore import QSharedMemory, Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QMessageBox, QSplashScreen

from tidyai import __version__
from tidyai.actions.autostart import TRAY_FLAG
from tidyai.core import paths
from tidyai.core.config import ConfigStore
from tidyai.core.container import Services
from tidyai.core.db import Database
from tidyai.core.elevation import RESTART_FLAG
from tidyai.core.i18n import configure, tr
from tidyai.core.logging import setup_logging
from tidyai.ui.icons import app_icon, splash_pixmap
from tidyai.ui.main_window import MainWindow
from tidyai.ui.single_instance import ask_to_show, listen_for_show
from tidyai.ui.theme import apply_theme, preferred_font

APP_ORG = "TidyAI"
APP_DOMAIN = "tidyai.local"
_SINGLE_INSTANCE_KEY = "TidyAI-single-instance-v1"
_FAULT_FILE: object | None = None


def is_testing() -> bool:
    return os.environ.get("TIDYAI_TESTING") == "1"


class SingleInstanceGuard:
    """Prevents two copies from mutating the same database concurrently."""

    def __init__(self, key: str = _SINGLE_INSTANCE_KEY) -> None:
        self._memory = QSharedMemory(key)
        self._held = False

    def acquire(self) -> bool:
        if self._memory.attach():
            self._memory.detach()
            return False
        self._held = self._memory.create(1)
        return self._held

    def release(self) -> None:
        if self._held and self._memory.isAttached():
            self._memory.detach()
        self._held = False


def acquire_instance(guard: SingleInstanceGuard, *, wait_s: float = 0.0) -> bool:
    """Take the single-instance lock, optionally waiting for a closing copy."""
    deadline = time.monotonic() + wait_s
    while not guard.acquire():
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.25)
    return True


def install_crash_handler(log_directory: Path | None = None) -> None:
    """Log unhandled exceptions and show a friendly dialog when possible."""
    global _FAULT_FILE
    directory = log_directory or paths.log_dir()
    directory.mkdir(parents=True, exist_ok=True)
    fault_path = directory / "faults.log"
    try:
        _FAULT_FILE = fault_path.open("a", encoding="utf-8")
        faulthandler.enable(_FAULT_FILE)
    except OSError:  # pragma: no cover - rare filesystem issue
        pass

    def hook(exc_type: type[BaseException], exc: BaseException, tb: object) -> None:
        logger.opt(exception=(exc_type, exc, tb)).critical("Unhandled exception")  # type: ignore[arg-type]
        if is_testing() or QApplication.instance() is None:
            return
        with suppress(Exception):  # pragma: no cover - never mask the original error
            QMessageBox.critical(
                None,
                "TidyAI",
                f"{tr('common.error')}\n\n{exc_type.__name__}: {exc}\n\n{fault_path.parent}",
            )

    sys.excepthook = hook


def create_application(argv: list[str] | None = None) -> QApplication:
    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(argv or sys.argv)
    app.setApplicationName("TidyAI")
    app.setApplicationDisplayName("TidyAI")
    app.setOrganizationName(APP_ORG)
    app.setApplicationVersion(__version__)
    app.setWindowIcon(app_icon())
    app.setFont(preferred_font())
    return app


def build_services() -> Services:
    paths.ensure_dirs()
    store = ConfigStore()
    config = store.load()
    configure(config.ui.language)
    database = Database()
    return Services(store=store, db=database)


def main(argv: list[str] | None = None) -> int:
    paths.ensure_dirs()
    log_path = setup_logging(debug=os.environ.get("TIDYAI_DEBUG") == "1")
    install_crash_handler()
    logger.info("TidyAI {} starting (log: {})", __version__, log_path)

    app = create_application(argv)

    guard = SingleInstanceGuard()
    restarting = RESTART_FLAG in (sys.argv if argv is None else argv)
    if not is_testing() and not acquire_instance(guard, wait_s=15.0 if restarting else 0.0):
        if ask_to_show():
            return 0
        QMessageBox.information(
            None,
            "TidyAI",
            tr("app.already_running"),
        )
        return 0

    services = build_services()
    apply_theme(services.config)

    # The splash covers the real work of building the window and nothing more.
    in_tray = TRAY_FLAG in (sys.argv if argv is None else argv)
    splash: QSplashScreen | None = None
    if not is_testing() and not in_tray:
        splash = QSplashScreen(splash_pixmap())
        splash.show()
        app.processEvents()
    window = MainWindow(services)
    # Started with Windows: stay out of the way, behind the tray icon.
    if not (in_tray and window.ensure_tray()):
        window.show()
    # Hiding the last window must not end a program that lives in the tray.
    app.setQuitOnLastWindowClosed(False)
    app.lastWindowClosed.connect(
        lambda: app.quit() if window.tray is None or not window.tray.isVisible() else None
    )
    if not is_testing():
        listen_for_show(window, window.bring_to_front)
    if splash is not None:
        splash.finish(window)
    logger.info("Window ready after {:.1f} s", time.time() - psutil.Process().create_time())
    if os.environ.get("TIDYAI_SMOKE") == "1":
        # Build check: prove the window opens, then leave without user input.
        QTimer.singleShot(1500, app.quit)

    try:
        return app.exec()
    finally:
        guard.release()
        logger.info("TidyAI stopped")


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
