"""Optimizer, assistant, history and settings pages with fake back ends."""

from __future__ import annotations

from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

import tidyai.ui.pages.history as history_ui
import tidyai.ui.pages.optimizer as optimizer_ui
from tests.unit.test_optimizer import RUN, FakePower, FakeRegistry, entry
from tidyai.actions import OptimizerService, StartupController, TweakController
from tidyai.ai import AiAdvisor, MockProvider
from tidyai.core.config import LLMConfig, PrivacyConfig
from tidyai.core.container import Services
from tidyai.core.i18n import configure, tr
from tidyai.safety import RestorePointResult
from tidyai.ui.main_window import MainWindow
from tidyai.ui.pages.dashboard import uptime_text
from tidyai.ui.theme import apply_theme, build_stylesheet
from tidyai.ui.widgets.dialogs import TypedConfirmDialog

pytestmark = pytest.mark.ui


class Confirm:
    def __init__(self, *args: object) -> None:
        pass

    def exec(self) -> bool:
        return True


@pytest.fixture
def wired(services: Services, tmp_path: Path) -> Services:
    entries = [entry()]
    services.advisor = AiAdvisor(
        services.db, MockProvider(), llm=LLMConfig(), privacy=PrivacyConfig()
    )
    services.optimizer = OptimizerService(
        services.db,
        startup_loader=lambda: entries,
        process_loader=list,
        controller=StartupController(
            tmp_path / "Startup",
            tmp_path / "backup",
            registry=FakeRegistry({(RUN, "Steam"): ("steam.exe", 1)}),
        ),
        power_backend=FakePower(),
        tweaks=TweakController(FakeRegistry()),
        restore_point_factory=lambda: RestorePointResult(created=False, reason="admin_required"),
    )
    return services


def test_optimize_then_undo_from_history(
    qtbot: QtBot, wired: Services, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(optimizer_ui, "MessageBox", Confirm)
    monkeypatch.setattr(history_ui, "MessageBox", Confirm)
    apply_theme(wired.config)
    window = MainWindow(wired)
    qtbot.addWidget(window)
    window.show()
    page = window.optimizer_page
    window.show_page("optimizer")
    qtbot.waitUntil(lambda: page._state is not None and not page._busy, timeout=5000)
    page.set_mode("performance")
    assert not page.apply_button.isEnabled()
    page.analyze()
    qtbot.waitUntil(lambda: page._result is not None and not page._busy, timeout=5000)
    boxes = [card.checkbox for card in page.cards if card.checkbox is not None]
    assert boxes and len(page.startup_rows) == 1
    for box in boxes:
        box.setChecked(True)
    assert page.apply_button.isEnabled()
    page.apply_selected()
    qtbot.waitUntil(lambda: not page._busy, timeout=5000)
    changes = len(boxes)
    assert len(wired.db.list_actions()) == changes
    assert wired.db.first_metrics("before") is not None

    history = window.history_page
    window.show_page("history")
    history.refresh()
    table = history.tables["changes"]
    assert table.topLevelItemCount() == changes
    assert not history.undo_button.isEnabled()
    table.topLevelItem(0).setSelected(True)
    assert history.undo_button.isEnabled()
    history.undo_selected()
    qtbot.waitUntil(lambda: not history._busy, timeout=5000)
    assert any(action.status == "undone" for action in wired.db.list_actions())

    for name in ("scans", "audit", "changes"):
        history.show_tab(name)
    target = tmp_path / "report.md"
    history.export_to("md", target)
    qtbot.waitUntil(history.md_button.isEnabled, timeout=5000)
    assert target.exists()


def test_assistant_answers_offline(qtbot: QtBot, wired: Services) -> None:
    window = MainWindow(wired)
    qtbot.addWidget(window)
    window.show()
    page = window.assistant_page
    assert not page.send_button.isEnabled()
    page.input.setText(tr("assistant.q_slow"))
    assert page.send_button.isEnabled()
    page.send()
    qtbot.waitUntil(lambda: len(page.messages) == 3 and not page._busy, timeout=15000)
    assert page.messages[-1].text
    page.clear_chat()
    assert len(page.messages) == 1


def test_language_and_theme_switch_live(qtbot: QtBot, services: Services) -> None:
    window = MainWindow(services)
    qtbot.addWidget(window)
    window.show()
    settings = window.settings_page
    try:
        settings.language_combo.setCurrentIndex(1)
        assert window.cleaner_page.title_label.text() == "Cleaner"
        assert window.cleaner_page.scan_button.text() == tr("cleaner.scan")
    finally:
        configure("uk")
        window.retranslate()
    dark = build_stylesheet()
    settings.theme_combo.setCurrentIndex(1)
    assert build_stylesheet() != dark
    settings.set_accent("#3B82F6")
    assert services.config.ui.accent_color == "#3B82F6"
    settings.theme_combo.setCurrentIndex(0)


def test_permanent_delete_needs_the_word(qtbot: QtBot, services: Services) -> None:
    window = MainWindow(services)
    qtbot.addWidget(window)
    dialog = TypedConfirmDialog(window)
    assert not dialog.yesButton.isEnabled()
    dialog.edit.setText("delete")
    assert not dialog.yesButton.isEnabled()
    dialog.edit.setText("DELETE")
    assert dialog.yesButton.isEnabled()
    assert dialog.validate()
    dialog.close()


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [(300, "5 хв"), (7500, "2 год 5 хв"), (90000, "1 д 1 год")],
)
def test_uptime_is_translated(seconds: int, expected: str) -> None:
    configure("uk")
    assert uptime_text(seconds) == expected


def test_layout_adapts_to_the_window(qtbot: QtBot, services: Services) -> None:
    window = MainWindow(services)
    qtbot.addWidget(window)
    window.resize(1500, 900)
    window.show()
    assert window._rail_wide
    window.resize(1000, 650)
    qtbot.waitUntil(lambda: window._rail_wide is False, timeout=2000)
    dashboard = window.dashboard_page
    dashboard.resize(800, 600)
    qtbot.waitUntil(lambda: dashboard._tile_columns == 2, timeout=2000)
    window.show_page("settings")
    settings = window.settings_page
    assert not settings.roots_list.isVisibleTo(settings)
    assert settings.search_list.isVisibleTo(settings)
    window.resize(1500, 900)
    qtbot.waitUntil(lambda: window._rail_wide is True, timeout=2000)
