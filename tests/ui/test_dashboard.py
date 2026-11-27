"""Dashboard behaviour with a deterministic fake collector."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt
from pytestqt.qtbot import QtBot

from tidyai.core.container import Services
from tidyai.ui.main_window import MainWindow
from tidyai.ui.pages.dashboard import DashboardPage
from tidyai.ui.theme import apply_theme
from tidyai.ui.widgets.guide import main_advice


@pytest.mark.ui
def test_dashboard_populates_hardware_and_health(qtbot: QtBot, services: Services) -> None:
    apply_theme(services.config)
    window = MainWindow(services)
    qtbot.addWidget(window)
    window.show()
    page = window.dashboard_page
    assert isinstance(page, DashboardPage)

    qtbot.waitUntil(lambda: page._snapshot is not None, timeout=3000)
    assert "Ryzen" in page.cpu_card.title_value.text()
    assert "NVIDIA" in page.gpu_card.title_value.text()
    assert "Windows 11" in page.os_card.title_value.text()
    assert "ASUS" in page.board_card.title_value.text()
    assert page._health is not None
    assert 0 <= page._health.score <= 100
    assert page.health_ring._target == page._health.score
    assert page.tile_startup.value_label.text() == "4"

    page._tick()
    assert page.sparkline.samples()[0]


@pytest.mark.ui
def test_dashboard_shows_last_scan(qtbot: QtBot, services: Services) -> None:
    scan_id = services.db.start_scan("scan")
    services.db.finish_scan(scan_id, status="complete", total_size_bytes=3 * 1024**3, item_count=42)
    window = MainWindow(services)
    qtbot.addWidget(window)
    window.show()
    page = window.dashboard_page
    qtbot.waitUntil(lambda: page._snapshot is not None, timeout=3000)
    assert "3.0 ГБ" in page.free_value.text()
    assert "42" in page.last_scan_label.text()


@pytest.mark.ui
def test_dashboard_buttons_navigate(qtbot: QtBot, services: Services) -> None:
    window = MainWindow(services)
    qtbot.addWidget(window)
    window.show()
    page = window.dashboard_page
    qtbot.waitUntil(page.scan_button.isEnabled, timeout=3000)
    page.scan_button.click()
    qtbot.waitUntil(
        lambda: window.stackedWidget.currentWidget() is window.cleaner_page, timeout=2000
    )
    window.show_page("dashboard")
    qtbot.waitUntil(
        lambda: window.stackedWidget.currentWidget() is window.dashboard_page, timeout=2000
    )
    qtbot.waitUntil(page.scan_button.isEnabled, timeout=3000)
    page.optimize_button.click()
    qtbot.waitUntil(
        lambda: window.stackedWidget.currentWidget() is window.optimizer_page, timeout=2000
    )


@pytest.mark.ui
def test_dashboard_handles_collector_failure(
    qtbot: QtBot, services: Services, monkeypatch: pytest.MonkeyPatch
) -> None:
    class BrokenCollector:
        def collect_static(self, *, refresh: bool = False) -> object:
            raise RuntimeError("WMI exploded")

        def refresh_live(self, snapshot: object = None) -> object:
            raise RuntimeError("unreachable")

        def disk_io_rates(self) -> tuple[float, float]:
            return (0.0, 0.0)

    services.collector = BrokenCollector()
    window = MainWindow(services)
    qtbot.addWidget(window)
    window.show()
    page = window.dashboard_page
    qtbot.waitUntil(lambda: page._loading is False, timeout=3000)
    assert page._snapshot is None
    assert page.scan_button.isEnabled()


@pytest.mark.ui
def test_main_advice_picks_the_most_urgent() -> None:
    def disk(free: int, smart: str = "ok") -> SimpleNamespace:
        return SimpleNamespace(label="C", total_bytes=100, free_bytes=free, smart=smart)

    def pick(*disks: SimpleNamespace, junk: int | None = 0, startup: int = 0) -> str:
        snapshot = SimpleNamespace(disks=list(disks))
        return main_advice(snapshot, junk=junk, startup_count=startup).key  # type: ignore[arg-type]

    assert pick(disk(5, "failing"), junk=None) == "failing"
    assert pick(disk(5), junk=None) == "space"
    assert pick(disk(60), junk=None) == "first"
    assert pick(disk(60), junk=2 * 1024**3) == "junk"
    assert pick(disk(60), startup=20) == "startup"
    assert pick(disk(60)) == "fine"
    assert main_advice(None, junk=None, startup_count=0).key == "first"


@pytest.mark.ui
def test_dashboard_first_steps_and_links(qtbot: QtBot, services: Services) -> None:
    window = MainWindow(services)
    qtbot.addWidget(window)
    window.show()
    page = window.dashboard_page
    qtbot.waitUntil(lambda: page._snapshot is not None, timeout=3000)
    assert page.welcome.isVisible()
    page.welcome.dismiss_button.click()
    assert services.config.ui.welcome_done and not page.welcome.isVisible()
    assert not MainWindow(services).dashboard_page.welcome.isVisibleTo(window)
    qtbot.mouseClick(page.tile_space, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(
        lambda: window.stackedWidget.currentWidget() is window.analyzer_page, timeout=2000
    )
