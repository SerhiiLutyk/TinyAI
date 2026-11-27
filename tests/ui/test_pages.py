"""Optimizer, assistant, history and settings pages with fake back ends."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtWidgets import QDialog, QLabel, QTreeWidgetItem
from pytestqt.qtbot import QtBot

import tidyai.ui.pages.analyzer as analyzer_ui
import tidyai.ui.pages.history as history_ui
import tidyai.ui.pages.optimizer as optimizer_ui
from tests.unit.test_optimizer import RUN, FakePower, FakeRegistry, entry
from tidyai.actions import OptimizerService, StartupController, TweakController
from tidyai.ai import AiAdvisor, MockProvider
from tidyai.ai.plan import build_chat_prompt
from tidyai.core.config import LLMConfig, PrivacyConfig
from tidyai.core.container import Services
from tidyai.core.i18n import configure, tr
from tidyai.safety import RestorePointResult, RiskLevel
from tidyai.ui.main_window import MainWindow
from tidyai.ui.pages.dashboard import uptime_text
from tidyai.ui.shortcuts import restore_geometry, run_on_current
from tidyai.ui.theme import apply_theme, build_stylesheet
from tidyai.ui.widgets.dialogs import TypedConfirmDialog
from tidyai.ui.widgets.payload_dialog import PayloadPreviewDialog, confirm_payload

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


def test_window_remembers_page_and_size(qtbot: QtBot, services: Services) -> None:
    window = MainWindow(services)
    qtbot.addWidget(window)
    window.setGeometry(60, 60, 1100, 700)
    window.show()
    window.show_page("history")
    window.close()
    assert services.config.ui.start_page == "history"
    assert services.config.ui.window_geometry.startswith("60,60,1100,700")

    again = MainWindow(services)
    qtbot.addWidget(again)
    assert again.stackedWidget.currentWidget() is again.history_page
    assert again.width() == 1100
    assert not restore_geometry(again, "99999,99999,500,500,0")
    assert not restore_geometry(again, "broken")


def test_shortcuts_act_on_the_current_page(
    qtbot: QtBot, services: Services, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = MainWindow(services)
    qtbot.addWidget(window)
    window.show()
    called: list[str] = []
    monkeypatch.setattr(window.history_page, "refresh_action", lambda: called.append("f5"))
    window.show_page("history")
    run_on_current(window, "refresh_action")
    run_on_current(window, "cancel_action")
    assert called == ["f5"]


def test_preview_is_off_and_can_be_dismissed_forever(
    qtbot: QtBot, services: Services, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert services.config.llm.always_preview is False
    services.config.llm.always_preview = True

    def accept(dialog: PayloadPreviewDialog) -> int:
        dialog.never_again.setChecked(True)
        return int(QDialog.DialogCode.Accepted)

    monkeypatch.setattr(PayloadPreviewDialog, "exec", accept)
    assert confirm_payload(build_chat_prompt("q", {}), None, services)
    assert services.config.llm.always_preview is False


def test_advisor_is_reused_until_settings_change(services: Services) -> None:
    first = services.get_advisor()
    assert services.get_advisor() is first
    services.config.privacy.max_candidates = 7
    assert services.get_advisor() is not first


def test_disk_item_menu(qtbot: QtBot, services: Services, tmp_path: Path) -> None:
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "a.log").write_bytes(b"x" * 10)
    window = MainWindow(services)
    qtbot.addWidget(window)
    window.show()
    window.show_page("analyzer")
    page = window.analyzer_page
    page.set_target(str(tmp_path / "data"))
    page.start_scan()
    qtbot.waitUntil(lambda: page.scan is not None and not page._busy, timeout=5000)
    node = page.scan.root.children[0]
    menu = page.item_menu(node)
    assert len(menu.menuActions()) == 5
    assert page.current is node


def test_disk_check_boxes_delete_several_and_stay_in_the_folder(
    qtbot: QtBot, services: Services, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Yes(Confirm):
        yesButton = cancelButton = SimpleNamespace(setText=lambda _text: None)

    monkeypatch.setattr(analyzer_ui, "MessageBox", Yes)
    inner = tmp_path / "data" / "outer" / "inner"
    inner.mkdir(parents=True)
    for index in range(6):
        (inner / f"f{index}.bin").write_bytes(b"x" * (600 - index))
    window = MainWindow(services)
    qtbot.addWidget(window)
    window.resize(1500, 1000)
    window.show()
    window.show_page("analyzer")
    page = window.analyzer_page
    page.set_target(str(tmp_path / "data"))
    page.start_scan()
    qtbot.waitUntil(lambda: page.scan is not None and not page._busy, timeout=5000)
    table = page.tables["folder"]
    folder = page.scan.root.children[0].children[0]
    page.reveal(folder.children[0])
    qtbot.wait(100)

    def row_of(node: object) -> QTreeWidgetItem:
        return next(
            row for row in page._rows(table) if row.data(0, Qt.ItemDataRole.UserRole) is node
        )

    first, second, third = folder.children[1], folder.children[3], folder.children[4]

    def shown(node: object) -> QRect:
        table.scrollToItem(row_of(node))
        qtbot.waitUntil(
            lambda: table.viewport().rect().contains(table.visualItemRect(row_of(node)).center())
        )
        return table.visualItemRect(row_of(node))

    for node in (first, second):
        # A real click on the box, where the Fluent delegate draws it.
        rect = shown(node)
        left = table.visualRect(table.indexFromItem(row_of(node))).x()
        qtbot.mouseClick(
            table.viewport(),
            Qt.MouseButton.LeftButton,
            pos=QPoint(left + 32, rect.center().y()),
        )
    assert list(page.marked.values()) == [first, second]
    # Clicking another row looks at it and keeps the ticks.
    qtbot.mouseClick(
        table.viewport(),
        Qt.MouseButton.LeftButton,
        pos=shown(third).center(),
    )
    assert page.current is third and len(page.marked) == 2
    assert page.mark_bar.isVisible() and "2" in page.mark_label.text()
    # The same item is ticked in the list of the largest files too.
    largest = page.tables["largest"]
    ticked = [
        row.data(0, Qt.ItemDataRole.UserRole)
        for row in page._rows(largest)
        if row.checkState(0) == Qt.CheckState.Checked
    ]
    assert sorted(node.name for node in ticked) == ["f1.bin", "f3.bin"]

    paths = [first.path, second.path]
    kept = third.path
    page.delete_marked_forever()
    qtbot.waitUntil(lambda: not paths[1].exists() and not page._busy, timeout=5000)
    qtbot.waitUntil(lambda: not page.marked, timeout=5000)
    assert not paths[0].exists() and kept.exists()
    assert not page.mark_bar.isVisible()
    assert page.folder is page.scan.root and row_of(folder).isExpanded()

    # Unticking everything hides the bar.
    row_of(third).setCheckState(0, Qt.CheckState.Checked)
    assert page.mark_bar.isVisible()
    page.clear_marks()
    assert not page.mark_bar.isVisible()
    assert row_of(third).checkState(0) == Qt.CheckState.Unchecked

    # Deleting the opened folder from another tab keeps that tab.
    page.open_folder(folder)
    page.show_tab("largest")
    page.marked[id(folder)] = folder
    page.delete_marked_forever()
    qtbot.waitUntil(lambda: not inner.exists() and not page._busy, timeout=5000)
    qtbot.waitUntil(lambda: not page.marked, timeout=5000)
    assert page.tab == "largest" and page.folder is not None and page.folder.name == "outer"


def test_assistant_doubts_are_left_unticked(qtbot: QtBot, services: Services) -> None:
    page = MainWindow(services).cleaner_page
    qtbot.addWidget(page.window())

    def item(item_id: str, category: str) -> SimpleNamespace:
        return SimpleNamespace(id=item_id, category_id=category)

    items = (item("a", "temp"), item("b", "temp"), item("c", "large"), item("d", "large"))
    page._groups = {
        "temp": SimpleNamespace(risk=RiskLevel.SAFE),
        "large": SimpleNamespace(risk=RiskLevel.REVIEW),
    }
    page._result = SimpleNamespace(items_for=lambda _keys: items)
    verdicts = {
        "a": SimpleNamespace(final_risk=RiskLevel.SAFE),
        "b": SimpleNamespace(final_risk=RiskLevel.REVIEW),
        "c": SimpleNamespace(final_risk=RiskLevel.REVIEW),
        "d": SimpleNamespace(final_risk=RiskLevel.KEEP),
    }
    page._advice = SimpleNamespace(verdicts=verdicts)
    # "Review" is only a doubt inside a category that was meant to be safe.
    assert page._cautious() == {"b", "d"}
    page._result = page._advice = None
    assert page._cautious() == set()


def test_ai_settings_offer_three_choices(qtbot: QtBot, services: Services) -> None:
    window = MainWindow(services)
    qtbot.addWidget(window)
    window.show()
    window.show_page("settings")
    page = window.settings_page
    page.select_mode("off")
    assert services.config.llm.provider == "mock"
    assert not page.cloud_row.isVisible() and not page.key_row.isVisible()
    assert not page.advanced.isVisible()
    page.select_mode("cloud")
    assert services.config.llm.provider == "groq"
    assert not services.config.llm.offline_mode
    assert page.cloud_row.isVisible() and page.key_row.isVisible()
    page.cloud_combo.setCurrentIndex(1)
    assert services.config.llm.provider == "gemini"
    page.select_mode("cloud")  # the chosen service stays
    assert services.config.llm.provider == "gemini"
    page.toggle_advanced()
    assert page.advanced.isVisible() and page.model_row.isVisible()
    page.select_mode("local")
    assert services.config.llm.provider == "ollama" and not page.key_row.isVisible()


def test_disk_search_and_small_files(qtbot: QtBot, services: Services, tmp_path: Path) -> None:
    many = tmp_path / "data" / "many"
    many.mkdir(parents=True)
    for index in range(45):
        (many / f"file{index:02}.bin").write_bytes(b"x" * (500 - index))
    window = MainWindow(services)
    qtbot.addWidget(window)
    window.resize(1500, 1000)
    window.show()
    window.show_page("analyzer")
    page = window.analyzer_page
    page.set_target(str(tmp_path / "data"))
    page.start_scan()
    qtbot.waitUntil(lambda: page.scan is not None and not page._busy, timeout=5000)
    folder = page.scan.root.children[0]
    assert folder.other_files == 5 and len(folder.children) == 40
    size = folder.size

    def search(text: str) -> list[str]:
        page.search.setText(text)
        page.run_search()
        table = page.tables["search"]
        return [table.topLevelItem(i).text(0) for i in range(table.topLevelItemCount())]

    search("file44")
    qtbot.waitUntil(lambda: page.tab == "search", timeout=3000)
    # Not listed yet, so not found.
    assert page.tables["search"].topLevelItem(0).data(0, Qt.ItemDataRole.UserRole) is None
    search("")
    assert page.tab == "folder"

    page.open_folder(folder)
    table = page.tables["folder"]
    small = table.topLevelItem(table.topLevelItemCount() - 1)
    small.setExpanded(True)
    qtbot.waitUntil(lambda: folder.other_files == 0, timeout=3000)
    assert len(folder.children) == 45 and folder.size == size
    assert table.topLevelItemCount() == 45

    search("FILE44")
    qtbot.waitUntil(lambda: page.tab == "search", timeout=3000)
    qtbot.waitUntil(lambda: page.tables["search"].topLevelItemCount() == 1, timeout=3000)
    row = page.tables["search"].topLevelItem(0)
    row.setCheckState(0, Qt.CheckState.Checked)
    assert [node.name for node in page.marked.values()] == ["file44.bin"]


def test_cleaner_lists_one_category_and_picks_one_file(qtbot: QtBot, services: Services) -> None:
    window = MainWindow(services)
    qtbot.addWidget(window)
    page = window.cleaner_page
    items = tuple(
        SimpleNamespace(
            id=name, category_id="large", size_bytes=10, file_count=1, path=Path("C:/x") / name
        )
        for name in ("a", "b")
    )
    page._groups = {"large": SimpleNamespace(risk=RiskLevel.REVIEW, items=items, has_items=True)}
    page._result = SimpleNamespace(
        items_for=lambda keys: items if "large" in keys else (),
        total_bytes=20,
        category_count=1,
    )
    page.cards.setdefault("large", next(iter(page.cards.values())))
    page.show_category("large")
    assert page.preview.topLevelItemCount() == 2
    assert not page._selected_items()
    page.preview.topLevelItem(1).setCheckState(0, Qt.CheckState.Checked)
    assert [item.id for item in page._selected_items()] == ["b"]
    page.show_category(None)
    assert not page.all_button.isVisibleTo(page)


def test_optimizer_select_all_counts(qtbot: QtBot, wired: Services) -> None:
    window = MainWindow(wired)
    qtbot.addWidget(window)
    window.show()
    window.show_page("optimizer")
    page = window.optimizer_page
    qtbot.waitUntil(lambda: page._state is not None and not page._busy, timeout=5000)
    page.analyze()
    qtbot.waitUntil(lambda: page._result is not None and not page._busy, timeout=5000)
    boxes = page._boxes()
    assert boxes
    page.toggle_all()
    assert all(box.isChecked() for box in boxes)
    assert f"({len(boxes)})" in page.apply_button.text()
    page.toggle_all()
    assert not any(box.isChecked() for box in boxes)
    assert "(" not in page.apply_button.text()


def test_long_names_stay_inside_the_disk_panel(
    qtbot: QtBot, services: Services, tmp_path: Path
) -> None:
    name = "netrtwlane01.inf_amd64_e88ba65a7546f702" + "x" * 60
    (tmp_path / "data" / name).mkdir(parents=True)
    (tmp_path / "data" / name / "a.inf").write_bytes(b"x")
    window = MainWindow(services)
    qtbot.addWidget(window)
    window.resize(1280, 900)
    window.show()
    window.show_page("analyzer")
    page = window.analyzer_page
    page.set_target(str(tmp_path / "data"))
    page.start_scan()
    qtbot.waitUntil(lambda: page.scan is not None and not page._busy, timeout=5000)
    page.select(page.scan.root.children[0])
    page._bubble(f"Folder {name} holds a driver.", mine=False)
    qtbot.wait(200)
    area = page.chat_scroll
    # Only texts are measured: without fonts, offscreen buttons are far too wide.
    room = area.viewport().width()
    for label in area.widget().findChildren(QLabel):
        assert label.minimumSizeHint().width() <= room, label.text()
    assert page.name_label.minimumSizeHint().width() <= page.inspector.width()
    assert page.name_label.toolTip() == name
