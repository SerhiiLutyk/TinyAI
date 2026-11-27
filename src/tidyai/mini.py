"""The tray-only mode: memory figures and cleaning without the rest of TidyAI."""

from __future__ import annotations

import os
import sys

from loguru import logger
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication

from tidyai.core import paths
from tidyai.core.container import build_services
from tidyai.core.elevation import RESTART_FLAG, elevate_at_start
from tidyai.core.logging import log_own_memory, setup_logging
from tidyai.ui.icons import app_icon
from tidyai.ui.mini import MiniTray
from tidyai.ui.single_instance import (
    SingleInstanceGuard,
    acquire_instance,
    ask_to_show,
    listen_for_show,
)


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv if argv is None else argv
    paths.ensure_dirs()
    setup_logging(debug=os.environ.get("TIDYAI_DEBUG") == "1")
    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(arguments)
    app.setApplicationName("TidyAI")
    app.setWindowIcon(app_icon())
    app.setQuitOnLastWindowClosed(False)

    testing = os.environ.get("TIDYAI_TESTING") == "1"
    guard = SingleInstanceGuard()
    restarting = RESTART_FLAG in arguments
    if not testing and not acquire_instance(guard, wait_s=15.0 if restarting else 0.0):
        ask_to_show()
        return 0

    services = build_services()
    if not testing and elevate_at_start(
        services.config.memory.start_elevated, arguments, stay_hidden=True
    ):
        return 0
    tray = MiniTray(services, quit_app=app.quit, release=guard.release)
    tray.start()
    if not testing:
        # A second start means the user wants the whole program.
        listen_for_show(tray, tray.open_full)
    logger.info("Tray mode ready")
    if os.environ.get("TIDYAI_SMOKE"):

        def finish() -> None:
            log_own_memory("Tray mode")
            app.quit()

        QTimer.singleShot(4000, finish)
    return app.exec()
