"""Windows settings, process closing, diagnosis, goals and the optimizer page."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pytestqt.qtbot import QtBot

import tidyai.ui.pages.optimizer as optimizer_ui
from tests.support import make_snapshot
from tests.unit.test_optimizer import RUN, FakePower, FakeRegistry, entry
from tidyai.actions import (
    TWEAKS,
    OptimizerService,
    StartupController,
    StartupError,
    TweakController,
    close_application,
    diagnose,
    sample_processes,
)
from tidyai.actions.programs import display_name, program_facts, program_note
from tidyai.actions.tweaks import REG_DWORD, WinTweakRegistry, find_tweak
from tidyai.ai import AiAdvisor, MockProvider, PlanContext, TweakFact
from tidyai.ai.plan import build_plan_payload, goal_kind, parse_plan, rule_plan
from tidyai.core.config import LLMConfig, PrivacyConfig
from tidyai.core.container import Services
from tidyai.core.db import Database
from tidyai.safety import ActionType, RestorePointResult, RiskLevel, UndoKind, UndoRecord
from tidyai.system.processes import ProcessInfo
from tidyai.ui.main_window import MainWindow


def advisor(db: Database) -> AiAdvisor:
    return AiAdvisor(db, MockProvider(), llm=LLMConfig(), privacy=PrivacyConfig())


def service(db: Database, tmp_path: Path, registry: FakeRegistry | None = None) -> Any:
    entries = [entry()]
    startup = FakeRegistry({(RUN, "Steam"): ("steam.exe", 1)})

    def load() -> list[Any]:
        return [item for item in entries if startup.read(RUN, item.value_name)]

    return OptimizerService(
        db,
        startup_loader=load,
        process_loader=lambda: [
            ProcessInfo(name="chrome.exe", ram_mb=2000, cpu_pct=4, instances=9),
            ProcessInfo(name="explorer.exe", ram_mb=200),
        ],
        controller=StartupController(tmp_path / "S", tmp_path / "B", registry=startup),
        power_backend=FakePower(),
        tweaks=TweakController(registry or FakeRegistry()),
        restore_point_factory=lambda: RestorePointResult(created=False, reason="x"),
    )


# -- settings ------------------------------------------------------------------
def test_tweak_catalogue_stays_per_user_and_harmless() -> None:
    forbidden = ("policies", "defender", "firewall", "services", "uac", "currentcontrolset")
    for tweak in TWEAKS:
        for setting in tweak.settings:
            assert not any(word in setting.key.lower() for word in forbidden)
            assert not setting.key.upper().startswith("HK")


def test_tweak_set_and_restore_exactly() -> None:
    tweak = find_tweak("game_recording_off")
    assert tweak is not None
    first = tweak.settings[0]
    registry = FakeRegistry({(first.key, first.name): ("1", REG_DWORD)})
    controller = TweakController(registry)
    assert not controller.is_on(tweak)
    record = controller.set(tweak, True)
    assert controller.is_on(tweak)
    assert controller.restore(record).ok
    assert registry.values == {(first.key, first.name): ("1", REG_DWORD)}


def test_absent_value_may_already_mean_on() -> None:
    controller = TweakController(FakeRegistry())
    states = controller.states()
    assert states["game_mode"] is True
    assert states["transparency_off"] is False


def test_half_written_tweak_is_rolled_back() -> None:
    class Failing(FakeRegistry):
        def write(self, key: str, name: str, value: str, kind: int) -> None:
            if name == "AppCaptureEnabled" and value == "0":
                raise OSError("denied")
            super().write(key, name, value, kind)

    registry = Failing()
    tweak = find_tweak("game_recording_off")
    assert tweak is not None
    with pytest.raises(OSError):
        TweakController(registry).set(tweak, True)
    assert registry.values == {}


@pytest.mark.parametrize(
    "row",
    [
        {"key": r"Software\Evil", "name": "x", "value": "1", "type": 4},
        {"key": TWEAKS[2].settings[0].key, "name": "EnableTransparency", "value": "a", "type": 4},
        {"key": TWEAKS[2].settings[0].key, "name": "EnableTransparency", "value": "1", "type": 1},
        {"name": "x"},
    ],
)
def test_tampered_tweak_undo_is_rejected(row: dict[str, object]) -> None:
    registry = FakeRegistry()
    record = UndoRecord(kind=UndoKind.TWEAK, target="t", data={"previous": [row]})
    assert not TweakController(registry).restore(record).ok
    assert registry.values == {}


def test_real_registry_refuses_unlisted_values() -> None:
    with pytest.raises(StartupError):
        WinTweakRegistry().read(r"Software\Microsoft\Windows", "Anything")


def test_switching_a_tweak_goes_through_history(db: Database, tmp_path: Path) -> None:
    registry = FakeRegistry()
    optimizer = service(db, tmp_path, registry)
    assert optimizer.set_tweak("transparency_off", True).ok
    assert optimizer.gather().tweaks["transparency_off"]
    assert optimizer.set_tweak("transparency_off", False).ok
    assert registry.values == {}  # restored, not overwritten with a default
    assert optimizer.set_tweak("transparency_off", False).ok  # writes the default
    assert not optimizer.set_tweak("nonsense", True).ok


def test_plan_applies_tweaks_for_a_goal(db: Database, tmp_path: Path) -> None:
    optimizer = service(db, tmp_path)
    state = optimizer.gather("balanced", goal="more FPS in games")
    result = optimizer.recommend(state, advisor(db), language="en")
    tweaks = {i.action.target_id for i in result.items if i.action.type is ActionType.APPLY_TWEAK}
    assert tweaks == {"game_recording_off", "transparency_off"}
    report = optimizer.apply(state, result.items)
    assert not report.failed
    after = optimizer.gather("balanced")
    again = optimizer._describe(result.items[0].action, after)
    assert not again.executable
    for action_id in report.action_ids:
        assert optimizer.undo(action_id).ok


def test_startup_switch_and_listing(db: Database, tmp_path: Path) -> None:
    optimizer = service(db, tmp_path)
    state = optimizer.gather()
    assert optimizer.disable_startup(state, state.entries[0].id).applied
    ((action_id, name),) = optimizer.disabled_startup()
    assert name == "Steam"
    assert not optimizer.gather().entries
    assert optimizer.undo(action_id).ok
    assert optimizer.disabled_startup() == []
    assert not optimizer.disable_startup(state, "s_unknown").applied


# -- goals ------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("goal", "kind"),
    [
        ("Хочу більше FPS у іграх", "games"),
        ("довше від батареї", "battery"),
        ("повільно вмикається", "boot"),
        ("щось інше", ""),
    ],
)
def test_goal_detection(goal: str, kind: str) -> None:
    assert goal_kind(goal) == kind


def test_goal_reaches_the_model_scrubbed() -> None:
    context = PlanContext(goal="alex wants FPS", tweaks=(TweakFact("game_mode"),))
    payload = build_plan_payload(context, PrivacyConfig(), username="alex")
    assert "alex" not in json.dumps(payload)
    assert payload["tweaks"][0]["meaning"]


def test_battery_and_boot_goals() -> None:
    saver = "a1841308-3541-4fab-bc81-f71556f20b4a"
    base = {
        "power_plans": [saver],
        "tweaks": [{"id": "transparency_off", "enabled": False, "recommended_for": []}],
        "startup_entries": [{"id": "s", "scope": "user", "impact": "medium"}],
    }
    battery = parse_plan(rule_plan({**base, "goal": "battery"}), provider="r")
    assert any(a.params.get("guid") == saver for a in battery.actions)
    assert any(a.type is ActionType.APPLY_TWEAK for a in battery.actions)
    boot = parse_plan(rule_plan({**base, "goal": "boot"}), provider="r")
    assert any(a.type is ActionType.DISABLE_STARTUP_ENTRY for a in boot.actions)
    assert not any(a.type is ActionType.APPLY_TWEAK for a in boot.actions)


# -- diagnosis and programs ----------------------------------------------------------
def test_diagnosis_orders_by_urgency() -> None:
    snapshot = make_snapshot(free_pct=3, ram_usage=95, smart="failing")
    snapshot = snapshot.model_copy(
        update={"os": snapshot.os.model_copy(update={"uptime_seconds": 20 * 86400})}
    )
    findings = diagnose(
        snapshot,
        startup=[entry(), entry("Discord")],
        processes=[ProcessInfo(name="a.exe", ram_mb=1)],
        tweak_states={"game_mode": False},
        recommended=["game_mode"],
        junk_bytes=20 * 1024**3,
    )
    by_id = {finding.id: finding.severity for finding in findings}
    assert by_id == {
        "memory": "bad",
        "disk": "bad",
        "smart": "bad",
        "uptime": "bad",
        "startup": "warn",
        "tweaks": "warn",
        "junk": "bad",
    }
    assert findings[0].severity == "bad" and findings[-1].severity == "warn"
    calm = diagnose(make_snapshot(), junk_bytes=0)
    assert {finding.severity for finding in calm} == {"ok"}
    assert diagnose(None) == []


def test_every_finding_has_translations() -> None:
    catalog = json.loads(Path("src/tidyai/core/locales/uk.json").read_text(encoding="utf-8"))
    for snapshot in (make_snapshot(), make_snapshot(free_pct=3, ram_usage=95, smart="failing")):
        for finding in diagnose(
            snapshot,
            startup=[entry()],
            tweak_states={"game_mode": True},
            recommended=["game_mode"],
            junk_bytes=0,
        ):
            assert finding.title_key in catalog and finding.detail_key in catalog


@pytest.mark.parametrize(
    ("name", "risk"),
    [
        ("SecurityHealth", RiskLevel.KEEP),
        ("Steam", RiskLevel.SAFE),
        ("OneDrive", RiskLevel.REVIEW),
        ("svchost.exe", RiskLevel.KEEP),
        ("mystery.exe", RiskLevel.REVIEW),
    ],
)
def test_program_notes(name: str, risk: RiskLevel) -> None:
    for language in ("uk", "en"):
        found, note = program_note(name, language)
        assert found is risk and note
    facts = program_facts(name, kind="running program", language="en", ram_mb=5, publisher="p")
    assert "path" not in facts and facts["rule_verdict"] == risk.value


def test_close_never_touches_protected_programs() -> None:
    posted: list[set[int]] = []

    def post(pids: Any) -> int:
        posted.append(set(pids))
        return 1

    assert close_application("chrome.exe", pids_of=lambda _: {4, 5}, post_close=post) == 1
    for name in ("explorer.exe", "SVCHOST.EXE", "TidyAI.exe", "MsMpEng.exe"):
        assert close_application(name, pids_of=lambda _: {1}, post_close=post) == 0
    assert close_application("gone.exe", pids_of=lambda _: set(), post_close=post) == 0
    assert posted == [{4, 5}]
    assert close_application("tidyai-no-such-program.exe") == 0


def test_sampling_lists_real_processes() -> None:
    sample = sample_processes(5, wait_s=0.05)
    assert 0 < len(sample) <= 5
    assert sample[0].ram_mb >= sample[-1].ram_mb


# -- page ------------------------------------------------------------------------------
class Confirm:
    def __init__(self, *args: object) -> None:
        pass

    def exec(self) -> bool:
        return True


@pytest.mark.ui
def test_optimizer_sections(
    qtbot: QtBot, services: Services, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(optimizer_ui, "MessageBox", Confirm)
    closed: list[str] = []
    services.app_closer = lambda name: closed.append(name) or 0
    services.advisor = advisor(services.db)
    registry = FakeRegistry()
    services.optimizer = service(services.db, tmp_path, registry)
    window = MainWindow(services)
    qtbot.addWidget(window)
    window.resize(1200, 800)
    window.show()
    window.show_page("optimizer")
    page = window.optimizer_page

    def idle() -> bool:
        return page._state is not None and not page._busy

    qtbot.waitUntil(idle, timeout=8000)
    assert page.finding_cards and not page.plan_card.isVisibleTo(page)

    page.show_section("tweaks")
    row = next(item for item in page.tweak_rows if item.tweak.id == "transparency_off")
    row.switch.setChecked(True)
    qtbot.waitUntil(lambda: idle() and bool(registry.values), timeout=8000)
    row = next(item for item in page.tweak_rows if item.tweak.id == "transparency_off")
    assert row.switch.isChecked()
    row.switch.setChecked(False)
    qtbot.waitUntil(lambda: idle() and not registry.values, timeout=8000)

    page.show_section("startup")
    page.startup_rows[0].switch.setChecked(False)
    qtbot.waitUntil(lambda: idle() and page.startup_rows[0].action_id is not None, timeout=8000)
    page.startup_rows[0].switch.setChecked(True)
    qtbot.waitUntil(lambda: idle() and page.startup_rows[0].entry is not None, timeout=8000)
    startup = page.startup_rows[0]
    page.explain_startup(startup)
    qtbot.waitUntil(lambda: startup.answer_box.isVisibleTo(startup), timeout=8000)

    page.show_section("processes")
    chrome, explorer = page.process_rows
    assert chrome.close_button.isEnabled() and not explorer.close_button.isEnabled()
    chrome.close_button.click()
    assert closed == ["chrome.exe"]
    page.explain_process(chrome)
    qtbot.waitUntil(lambda: chrome.answer_box.isVisibleTo(chrome), timeout=8000)

    page.use_goal("games")
    qtbot.waitUntil(lambda: idle() and page._result is not None, timeout=8000)
    assert page.section == "overview" and page.plan_card.isVisibleTo(page)
    page._open_target("startup")
    assert page.section == "startup"
    window.retranslate()


@pytest.mark.parametrize(
    ("kind", "words"),
    [("startup entry", "автозапуск"), ("running program", "закрити"), ("", "видалити")],
)
def test_offline_verdict_uses_the_right_verb(db: Database, kind: str, words: str) -> None:
    for verdict in ("safe", "review", "keep"):
        item = {"kind": kind, "rule_verdict": verdict, "rule_note": "n"}
        assert words in advisor(db).explain(item, "?").text


@pytest.mark.parametrize(
    ("raw", "shown"),
    [
        ("OneDrive Startup Task-S-1-5-21-154258033-17-1001", "OneDrive Startup Task"),
        ("MicrosoftEdgeAutoLaunch_B1242745B9D856B476FD060417708BC4", "MicrosoftEdgeAutoLaunch"),
        ("Opera GX scheduled Autoupdate 1754151001", "Opera GX scheduled Autoupdate"),
        ("Steam", "Steam"),
    ],
)
def test_display_name_drops_technical_noise(raw: str, shown: str) -> None:
    assert display_name(raw) == shown
