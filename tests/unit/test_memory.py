"""Memory release, automation, tray, autostart and the page (no real cleaning)."""

from __future__ import annotations

import subprocess
import sys
from typing import Any

import pytest
from PySide6.QtWidgets import QSystemTrayIcon
from pytestqt.qtbot import QtBot

from tests.unit.test_optimizer import FakeRegistry
from tidyai.actions.autostart import Autostart, launch_command
from tidyai.core.config import MemoryConfig
from tidyai.core.container import Services
from tidyai.core.elevation import relaunch_command
from tidyai.system.memory import (
    DEFAULT_REGIONS,
    REGION_IDS,
    RISKY_REGIONS,
    MemoryResult,
    MemoryStats,
    WindowsMemory,
    clean_memory,
    read_memory,
)
from tidyai.ui.main_window import MainWindow
from tidyai.ui.memory_monitor import THRESHOLD_COOLDOWN_S, MemoryMonitor
from tidyai.ui.single_instance import ask_to_show, listen_for_show
from tidyai.ui.tray import GlobalHotkey, MemoryTray, level_color, percent_icon

GB = 1024**3


def stats(percent: float = 50) -> MemoryStats:
    return MemoryStats(
        total=100 * GB,
        used=int(percent * GB),
        page_total=20 * GB,
        page_used=2 * GB,
        cache_total=4 * GB,
        cache_used=1 * GB,
    )


class FakeApi:
    def __init__(self, failures: dict[str, str] | None = None) -> None:
        self.calls: list[str] = []
        self.failures = failures or {}

    def release(self, region: str, *, elevated: bool) -> str | None:
        self.calls.append(region)
        if self.failures.get(region) == "raise":
            raise OSError("boom")
        return self.failures.get(region)


# -- reading and releasing -------------------------------------------------------
def test_real_memory_figures_are_consistent() -> None:
    current = read_memory()
    assert current.total > current.used > 0
    assert 0 <= current.page_used <= current.page_total
    assert 0 < current.cache_used <= current.cache_total < current.total
    assert 0 < current.percent < 100
    assert current.free == current.total - current.used
    assert MemoryStats().percent == MemoryStats().page_percent == 0
    assert MemoryStats().cache_percent == 0


def test_without_admin_only_working_sets_are_touched() -> None:
    api = FakeApi()
    readings = iter([stats(80), stats(60)])
    result = clean_memory(REGION_IDS, elevated=False, api=api, reader=lambda: next(readings))
    assert api.calls == ["working_set"]
    assert result.done == ("working_set",)
    assert len(result.skipped) == len(REGION_IDS) - 1
    assert result.freed == 20 * GB


def test_regions_run_in_order_and_failures_are_reported() -> None:
    api = FakeApi({"modified": "status 0xC0000061", "combine": "raise"})
    result = clean_memory(reversed(REGION_IDS), elevated=True, api=api, reader=stats)
    assert api.calls == list(REGION_IDS)
    assert dict(result.failed) == {"modified": "status 0xC0000061", "combine": "boom"}
    assert "standby" in result.done
    assert result.freed == 0
    assert "standby" not in DEFAULT_REGIONS and "modified" not in DEFAULT_REGIONS
    assert {"standby", "modified"} == RISKY_REGIONS
    assert tuple(MemoryConfig().regions) == DEFAULT_REGIONS


def test_real_api_trims_only_the_given_process() -> None:
    """Exercises the Windows call on a helper process owned by this test."""
    helper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"])
    try:
        api = WindowsMemory()
        assert api.trim_processes([helper.pid]) == 1
        assert api.trim_processes([0]) == 0
        assert api.release("system_cache", elevated=False) == "admin_required"
    finally:
        helper.kill()
        helper.wait()


# -- automation ------------------------------------------------------------------
def monitor_with(services: Services, percent: float, clock: list[float]) -> MemoryMonitor:
    runs: list[tuple[str, ...]] = []

    def cleaner(regions: tuple[str, ...], *, elevated: bool) -> MemoryResult:
        runs.append(regions)
        return MemoryResult(stats(percent), stats(percent - 10), done=("working_set",))

    services.memory_reader = lambda: stats(percent)
    services.memory_cleaner = cleaner
    services.admin_checker = lambda: False
    monitor = MemoryMonitor(services, clock=lambda: clock[0])
    monitor.runs = runs  # type: ignore[attr-defined]
    return monitor


def test_automation_is_off_by_default(services: Services) -> None:
    monitor = monitor_with(services, 99, [10_000.0])
    monitor.stats = stats(99)
    assert not monitor.due()


def test_threshold_with_cooldown(qtbot: QtBot, services: Services) -> None:
    clock = [0.0]
    monitor = monitor_with(services, 95, clock)
    services.config.memory.auto_threshold = True
    seen: list[bool] = []
    monitor.cleaned.connect(lambda _result, automatic: seen.append(automatic))
    monitor.tick()
    qtbot.waitUntil(lambda: seen == [True] and not monitor.busy, timeout=3000)
    monitor.tick()
    assert not monitor.busy  # still cooling down
    clock[0] = THRESHOLD_COOLDOWN_S + 1
    monitor.stats = stats(95)
    assert monitor.due()
    monitor.stats = stats(40)
    assert not monitor.due()
    row = services.db.list_audit()[0]
    assert (row.action, row.actor) == ("clean_memory", "auto")


def test_interval(services: Services) -> None:
    clock = [0.0]
    monitor = monitor_with(services, 20, clock)
    services.config.memory.auto_interval = True
    services.config.memory.interval_minutes = 5
    clock[0] = 299
    assert not monitor.due()
    clock[0] = 300
    assert monitor.due()
    monitor.busy = True
    assert not monitor.due()


def test_cleaner_failure_is_reported(qtbot: QtBot, services: Services) -> None:
    def broken(*_: object, **__: object) -> MemoryResult:
        raise RuntimeError("nope")

    services.memory_cleaner = broken
    monitor = MemoryMonitor(services)
    messages: list[str] = []
    monitor.failed.connect(messages.append)
    monitor.clean()
    qtbot.waitUntil(lambda: bool(messages) and not monitor.busy, timeout=3000)


def test_unattended_runs_skip_freezing_areas(qtbot: QtBot, services: Services) -> None:
    monitor = monitor_with(services, 50, [0.0])
    services.config.memory.regions = list(REGION_IDS)
    assert not RISKY_REGIONS & set(monitor.regions_for("auto"))
    assert not RISKY_REGIONS & set(monitor.regions_for("hotkey"))
    assert set(monitor.regions_for("manual")) == set(REGION_IDS)
    services.config.memory.auto_risky = True
    assert set(monitor.regions_for("auto")) == set(REGION_IDS)
    services.config.memory.auto_risky = False
    services.config.memory.regions = ["standby"]
    services.config.memory.auto_threshold = True
    monitor.stats = stats(99)
    assert not monitor.due() and not monitor.clean("hotkey")


def test_risky_manual_run_needs_a_yes(qtbot: QtBot, services: Services) -> None:
    monitor = monitor_with(services, 50, [0.0])
    monitor.elevated = True
    services.config.memory.regions = ["working_set", "standby"]
    asked: list[list[str]] = []

    def refuse(regions: list[str]) -> bool:
        asked.append(regions)
        assert not monitor.clean()  # no second run behind the open question
        return False

    monitor.confirm = refuse
    assert not monitor.clean() and not monitor.busy
    assert asked == [["standby"]]
    monitor.confirm = lambda _regions: True
    assert monitor.clean()
    qtbot.waitUntil(lambda: not monitor.busy, timeout=3000)
    services.config.memory.confirm_risky = False
    monitor.confirm = refuse
    assert monitor.clean()
    qtbot.waitUntil(lambda: not monitor.busy, timeout=3000)
    assert len(asked) == 1


def test_admin_restart_drops_the_tray_flag() -> None:
    _, parameters = relaunch_command(["x", "--tray"], frozen=True, executable="T.exe")
    assert "--tray" not in parameters


def test_volumes_are_listed() -> None:
    """Listing only: nothing is opened or flushed."""
    names = WindowsMemory().volumes()
    assert names and all(name.startswith("\\\\?\\Volume{") for name in names)
    assert not any(name.endswith("\\") for name in names)


def test_privileges_follow_what_the_token_holds() -> None:
    api = WindowsMemory()
    # Every user token holds this one; a made-up name is never granted.
    assert api._enable("SeChangeNotifyPrivilege")
    assert not api._enable("SeNoSuchPrivilege")


# -- background integration ---------------------------------------------------------
def test_autostart_writes_one_value_and_removes_it() -> None:
    registry = FakeRegistry()
    autostart = Autostart(registry)
    autostart.set(False)
    assert not autostart.enabled()
    autostart.set(True)
    ((_, name),) = registry.values
    assert name == "TidyAI" and autostart.enabled()
    autostart.set(False)
    assert registry.values == {}
    assert launch_command(frozen=True, executable=r"C:\a b\T.exe") == r'"C:\a b\T.exe" --tray'
    assert launch_command(frozen=False).endswith("-m tidyai --tray")


def test_tray_icon_and_menu(qtbot: QtBot) -> None:
    calls: list[str] = []
    tray = MemoryTray(
        on_open=lambda: calls.append("open"),
        on_clean=lambda: calls.append("clean"),
        on_exit=lambda: calls.append("exit"),
    )
    tray.show_stats(stats(93))
    assert "93%" in tray.toolTip()
    assert not percent_icon(100).isNull()
    assert level_color(10) != level_color(80) != level_color(95)
    for action in tray.menu.actions():
        action.trigger()
    tray.activated.emit(QSystemTrayIcon.ActivationReason.DoubleClick)
    tray.activated.emit(QSystemTrayIcon.ActivationReason.Context)
    assert calls == ["clean", "open", "exit", "open"]


def test_hotkey_off_is_harmless(qtbot: QtBot) -> None:
    hotkey = GlobalHotkey(lambda: None)
    assert hotkey.set_enabled(False)
    assert not hotkey.registered
    assert hotkey.nativeEventFilter(b"other", 0) == (False, 0)


def test_second_start_shows_the_first(qtbot: QtBot) -> None:
    name = "TidyAI-test-show"
    assert not ask_to_show(name, timeout_ms=100)
    shown: list[bool] = []
    holder = MemoryMonitor.__mro__[1]()  # any QObject will do as a parent
    server = listen_for_show(holder, lambda: shown.append(True), name)
    assert server is not None
    assert ask_to_show(name)
    qtbot.waitUntil(lambda: shown == [True], timeout=3000)
    server.close()


# -- page and window ------------------------------------------------------------------
@pytest.mark.ui
def test_memory_page(qtbot: QtBot, services: Services, monkeypatch: pytest.MonkeyPatch) -> None:
    def cleaner(regions: Any, *, elevated: bool) -> MemoryResult:
        return MemoryResult(stats(80), stats(70), done=("working_set",), skipped=("standby",))

    services.memory_reader = lambda: stats(80)
    services.memory_cleaner = cleaner
    services.admin_checker = lambda: False
    services.autostart_registry = FakeRegistry()
    monkeypatch.setattr(MemoryTray, "isSystemTrayAvailable", staticmethod(lambda: True))
    window = MainWindow(services)
    qtbot.addWidget(window)
    window.resize(1200, 800)
    window.show()
    window.show_page("memory")
    page = window.memory_page
    assert page.physical.gauge.percent == 80
    assert window.tray is None  # opt-in

    page.clean_now()
    qtbot.waitUntil(lambda: not window.memory_monitor.busy, timeout=3000)
    assert "10.0 GB" in page.result_label.text()
    page.physical.gauge.grab()
    assert page.page_file.gauge.percent == 10
    assert page.cache.gauge.percent == 25
    page._show_figures(MemoryStats(total=8 * GB, used=4 * GB))
    assert page.page_file.detail.text() != "0 B"

    for box in page.region_boxes.values():
        box.setChecked(False)
    assert not page.clean_button.isEnabled()
    page.region_boxes["working_set"].setChecked(True)
    assert services.config.memory.regions == ["working_set"]
    page.threshold_switch.setChecked(True)
    assert page.threshold_spin.isEnabled()
    page.apply_preset(REGION_IDS)
    assert services.config.memory.regions == list(REGION_IDS)
    page.apply_preset(DEFAULT_REGIONS)
    assert services.config.memory.regions == list(DEFAULT_REGIONS)
    monkeypatch.setattr(
        "tidyai.ui.pages.memory.MessageBox",
        lambda *_: type("Box", (), {"exec": lambda _self: 1})(),
    )
    assert page.confirm_risky(["standby"])
    for width in (900, 1700):
        window.resize(width, 900)
        qtbot.wait(20)
        page.chart.grab()
    assert page.freed_tile.value_label.text() == "10.0 GB"

    page.autostart_switch.setChecked(True)
    assert page.autostart.enabled() and window.tray is not None
    page.close_switch.setChecked(True)
    window.close()
    assert not window.isVisible() and window.memory_monitor.timer.isActive()
    window.bring_to_front()
    assert window.isVisible()
    window.retranslate()
    page.autostart_switch.setChecked(False)
    page.tray_switch.setChecked(False)
    assert window.tray is None

    page.tray_switch.setChecked(True)
    window.exit_application()
    assert not window.isVisible() and not window.memory_monitor.timer.isActive()
