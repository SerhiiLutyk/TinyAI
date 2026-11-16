"""UI smoke tests: every page must construct and be reachable."""

from __future__ import annotations

import pytest
from pytestqt.qtbot import QtBot

from tidyai.core.container import Services
from tidyai.ui.main_window import MainWindow
from tidyai.ui.theme import apply_theme


@pytest.mark.ui
def test_main_window_has_all_pages(qtbot: QtBot, services: Services) -> None:
    apply_theme(services.config)
    window = MainWindow(services)
    qtbot.addWidget(window)
    window.show()
    qtbot.waitExposed(window)

    names = ["dashboard", "cleaner", "optimizer", "assistant", "history", "settings", "about"]
    for name in names:
        assert window.page(name) is not None, name

    window.show_page("cleaner")
    assert window.stackedWidget.currentWidget() is window.page("cleaner")
    window.show_page("history")
    assert window.stackedWidget.currentWidget() is window.page("history")


@pytest.mark.ui
def test_window_minimum_size(qtbot: QtBot, services: Services) -> None:
    window = MainWindow(services)
    qtbot.addWidget(window)
    assert window.minimumWidth() == 1000
    assert window.minimumHeight() == 650


@pytest.mark.ui
def test_pages_retranslate(qtbot: QtBot, services: Services) -> None:
    window = MainWindow(services)
    qtbot.addWidget(window)
    window.retranslate()
    assert window.dashboard_page.title_label.text()
