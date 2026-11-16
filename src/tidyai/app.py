"""Application bootstrap: logging, single instance, theme, splash and window."""

from __future__ import annotations

import faulthandler
import os
import sys
from contextlib import suppress
from pathlib import Path

from loguru import logger
from PySide6.QtCore import QSharedMemory, Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QMessageBox, QSplashScreen

from tidyai import __version__
from tidyai.core import paths
from tidyai.core.config import ConfigStore
from tidyai.core.container import Services
from tidyai.core.db import Database
from tidyai.core.i18n import configure
from tidyai.core.logging import setup_logging
from tidyai.ui.icons import app_icon, splash_pixmap
from tidyai.ui.main_window import MainWindow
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
                "An unexpected error occurred.\n\n"
                f"{exc_type.__name__}: {exc}\n\n"
                f"Details were written to:\n{fault_path}",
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
    if not is_testing() and not guard.acquire():
        QMessageBox.information(
            None,
            "TidyAI",
            "TidyAI is already running. Look for it in the taskbar.",
        )
        return 0

    services = build_services()
    apply_theme(services.config)

    window = MainWindow(services)
    splash: QSplashScreen | None = None
    if not is_testing():
        splash = QSplashScreen(splash_pixmap())
        splash.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        splash.show()
        app.processEvents()

    def finish_startup() -> None:
        window.show()
        if splash is not None:
            splash.finish(window)

    if splash is not None:
        QTimer.singleShot(700, finish_startup)
    else:
        finish_startup()

    try:
        return app.exec()
    finally:
        guard.release()
        logger.info("TidyAI stopped")


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
