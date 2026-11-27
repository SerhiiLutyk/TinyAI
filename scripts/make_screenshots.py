"""Render every page with deterministic demo data into ``docs/screenshots``.

Nothing on the real PC is scanned or changed: a throw-away data directory, a
fake hardware collector, a fake file tree and the offline MockProvider are used.
The native Qt platform is required (``offscreen`` has no fonts on Windows).

Usage: ``python scripts/make_screenshots.py [--theme light] [--lang en]``
"""

from __future__ import annotations

import argparse
import atexit
import os
import shutil
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts")]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--theme", choices=("dark", "light"), default="dark")
    parser.add_argument("--lang", choices=("uk", "en"), default="uk")
    parser.add_argument("--out", type=Path, default=ROOT / "docs" / "screenshots")
    parser.add_argument("--size", default="1280x880", help="window size, WIDTHxHEIGHT")
    options = parser.parse_args()
    width, height = (int(part) for part in options.size.split("x"))

    # Neither %TEMP% nor Documents: the analyzer would rightly call demo files
    # temporary or personal.  The folder is removed when the script ends.
    public = Path(os.environ.get("PUBLIC") or tempfile.gettempdir())
    work = Path(tempfile.mkdtemp(prefix="tidyai-demo-", dir=public))
    # Also after an error: demo files must never stay behind.
    atexit.register(shutil.rmtree, work, ignore_errors=True)
    os.environ["TIDYAI_DATA_DIR"] = str(work / "appdata")
    os.environ["TIDYAI_OFFLINE"] = "1"
    os.environ["TIDYAI_TESTING"] = "1"

    from loguru import logger  # noqa: PLC0415
    from PySide6.QtCore import QThreadPool  # noqa: PLC0415
    from PySide6.QtWidgets import QScrollArea  # noqa: PLC0415
    from seed_demo_data import build_demo_services  # noqa: PLC0415

    from tidyai.app import create_application  # noqa: PLC0415
    from tidyai.core.i18n import configure, tr  # noqa: PLC0415
    from tidyai.ui.main_window import MainWindow  # noqa: PLC0415
    from tidyai.ui.theme import apply_theme  # noqa: PLC0415

    app = create_application(["tidyai-screenshots"])
    configure(options.lang)
    services = build_demo_services(work, language=options.lang, theme=options.theme)
    apply_theme(services.config)
    window = MainWindow(services)
    window.resize(width, height)
    window.show()
    options.out.mkdir(parents=True, exist_ok=True)

    def settle(condition: Callable[[], bool] = lambda: True, seconds: float = 1.4) -> None:
        started = time.monotonic()
        while time.monotonic() - started < 30:
            QThreadPool.globalInstance().waitForDone(10)
            app.processEvents()
            time.sleep(0.01)
            if time.monotonic() - started >= seconds and condition():
                return
        raise TimeoutError("the page did not finish loading")

    def grab(name: str) -> None:
        # Toasts would cover the content being documented.
        for toast in window.findChildren(object):
            if type(toast).__name__ == "InfoBar":
                toast.hide()  # type: ignore[attr-defined]
        app.processEvents()
        window.grab().save(str(options.out / f"{name}.png"))
        print(f"saved {name}.png")

    dashboard = window.dashboard_page
    settle(lambda: dashboard._snapshot is not None)
    for step in range(60):
        dashboard.sparkline.append(18 + (step * 7) % 31, 52 + step % 9, (step * 13) % 40)
    settle()
    grab("dashboard")

    window.show_page("cleaner")
    cleaner = window.cleaner_page
    cleaner.start_scan()
    settle(lambda: cleaner._result is not None)
    cleaner.analyze_with_ai()
    settle(lambda: not cleaner._advising)
    grab("cleaner")
    area = cleaner.findChild(QScrollArea)
    area.verticalScrollBar().setValue(area.verticalScrollBar().maximum())
    settle()
    grab("cleaner_review")

    window.show_page("analyzer")
    analyzer = window.analyzer_page
    analyzer.set_target(str(work / "DemoDrive"))
    analyzer.start_scan()
    settle(lambda: analyzer.scan is not None and not analyzer._busy)
    analyzer.select(analyzer.scan.largest[0])
    analyzer.ask(tr("analyzer.q_delete"))
    settle(lambda: not analyzer._asking)
    grab("analyzer")
    window.resize(1900, 1040)
    settle()
    grab("analyzer_wide")
    window.resize(width, height)
    settle()

    window.show_page("optimizer")
    optimizer = window.optimizer_page
    settle(lambda: optimizer._state is not None and not optimizer._busy)
    optimizer.set_mode("performance")
    optimizer.analyze()
    settle(lambda: optimizer._result is not None)
    first = next(card for card in optimizer.cards if card.checkbox is not None)
    first.checkbox.setChecked(True)
    settle()
    optimizer.findChild(QScrollArea).verticalScrollBar().setValue(0)
    settle()
    grab("optimizer")
    for section in ("startup", "tweaks", "processes"):
        optimizer.show_section(section)
        if section == "startup":
            optimizer.explain_startup(optimizer.startup_rows[0])
        settle()
        grab(f"optimizer_{section}")
    optimizer.show_section("overview")

    window.show_page("memory")
    window.memory_page.clean_now()
    settle(lambda: not window.memory_monitor.busy)
    grab("memory")

    window.show_page("apps")
    programs = window.apps_page
    settle(lambda: programs._loaded)
    programs.select(programs.visible_apps()[2].id)
    programs.ask(tr("apps.question"))
    settle(lambda: not programs._asking)
    grab("apps")

    window.show_page("assistant")
    assistant = window.assistant_page
    assistant.ask(tr("assistant.q_slow"))
    settle(lambda: len(assistant.messages) == 3)
    grab("assistant")

    for name in ("history", "settings", "about"):
        window.show_page(name)
        settle()
        grab(name)
    window.close()
    logger.remove()
    shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
