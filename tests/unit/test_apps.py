"""Installed programs: reading, rules, the uninstall gate and the page."""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest
from pytestqt.qtbot import QtBot

from tidyai.actions.uninstall import (
    SETTINGS_URI,
    AppsService,
    Command,
    app_facts,
    app_note,
    check_uninstall,
    split_command,
)
from tidyai.core.container import Services
from tidyai.safety import RiskLevel
from tidyai.system.apps import InstalledApp, RawEntry, list_apps, parse_entry
from tidyai.ui.main_window import MainWindow

GUID = "{12345678-ABCD-1234-ABCD-1234567890AB}"
UNINSTALLER = r"C:\Program Files\Some App\unins000.exe"


def entry(name: str = "Some App", per_user: bool = False, **values: Any) -> RawEntry:
    data = {"DisplayName": name, "UninstallString": f'"{UNINSTALLER}" /log', **values}
    return RawEntry(per_user, name, data)


def app(name: str = "Some App", **values: Any) -> InstalledApp:
    values.setdefault("uninstall_command", f'"{UNINSTALLER}"')
    return InstalledApp(key=values.pop("key", name), name=name, **values)


def check(item: InstalledApp, *, elevated: bool = False) -> Any:
    return check_uninstall(item, elevated=elevated, exists=lambda _: True, home=r"C:\Users\me")


# -- reading ------------------------------------------------------------------------
def test_components_updates_and_nameless_entries_are_hidden() -> None:
    for hidden in (
        entry(""),
        entry(SystemComponent=1),
        entry(ParentKeyName="Office"),
        entry(ReleaseType="Security Update"),
        entry("Update for Windows (KB5001234)"),
    ):
        assert parse_entry(hidden) is None


def test_fields_are_parsed_and_views_merged() -> None:
    first = entry(EstimatedSize=2048, InstallDate="20250131", Publisher="Acme\x00")
    broken = entry("Beta", EstimatedSize="big", InstallDate="20251399")
    found = list_apps(lambda: [broken, first, first])
    assert [item.name for item in found] == ["Beta", "Some App"]
    assert found[1].size_bytes == 2048 * 1024
    assert found[1].installed == date(2025, 1, 31)
    assert found[1].publisher == "Acme"
    assert found[0].size_bytes == 0 and found[0].installed is None


def test_the_real_list_can_be_read() -> None:
    """Read-only look at this PC's registry."""
    found = list_apps()
    assert all(item.name for item in found)


# -- rules and the gate ----------------------------------------------------------
@pytest.mark.parametrize(
    ("name", "risk"),
    [
        ("Microsoft Visual C++ 2015-2022 Redistributable (x64)", RiskLevel.KEEP),
        ("Microsoft .NET Runtime - 8.0", RiskLevel.KEEP),
        ("NVIDIA Graphics Driver 560", RiskLevel.KEEP),
        ("Intel(R) Chipset Device Software", RiskLevel.KEEP),
        ("Microsoft Edge", RiskLevel.KEEP),
        ("TidyAI", RiskLevel.KEEP),
        ("IObit Driver Booster", RiskLevel.SAFE),
        ("Ask Toolbar", RiskLevel.SAFE),
        ("IntelliJ IDEA", RiskLevel.REVIEW),
        ("ESET Security", RiskLevel.REVIEW),
        ("Reseter Pro", RiskLevel.REVIEW),
        ("Intel® Graphics Performance Analyzers", RiskLevel.REVIEW),
        ("NVIDIA App 11.0", RiskLevel.REVIEW),
        ("Intel(R) Graphics Driver", RiskLevel.KEEP),
        ("NVIDIA Графический драйвер 621.24", RiskLevel.KEEP),
        ("NVIDIA Аудиодрайвер HD 1.4", RiskLevel.KEEP),
    ],
)
def test_rules(name: str, risk: RiskLevel) -> None:
    assert app_note(app(name), "uk")[0] is risk
    assert check(app(name)).allowed is (risk is not RiskLevel.KEEP)


def test_facts_carry_no_paths_or_commands() -> None:
    item = app(
        location=r"C:\Users\me\App",
        version="2",
        size_bytes=5 * 1024**2,
        publisher="Acme",
        installed=date(2025, 1, 1),
    )
    facts = app_facts(item, "en", today=date(2025, 1, 11))
    assert facts["installed_days_ago"] == 10 and facts["size_mb"] == 5.0
    assert "unins" not in str(facts) and "Users" not in str(facts)


def test_windows_installer_command_is_rebuilt() -> None:
    for item in (
        app(key=GUID, windows_installer=True, uninstall_command=""),
        app(uninstall_command=f"MsiExec.exe /I{GUID} /quiet EVIL=1"),
    ):
        command = check(item).command
        assert command is not None
        assert command.program.lower().endswith(r"system32\msiexec.exe")
        assert command.parameters == f"/X{GUID}"


@pytest.mark.parametrize(
    ("command", "reason"),
    [
        ("", "no_command"),
        (r"cmd.exe /c rmdir /s /q C:\x", "interpreter"),
        (r'"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe" -c x', "interpreter"),
        (r"C:\Windows\System32\rundll32.exe x.dll,Remove", "interpreter"),
        ("msiexec.exe /x something", "interpreter"),
        (r'"C:\App\remove.bat"', "interpreter"),
        (r'"\\server\share\unins.exe"', "not_found"),
        (r'"unins.exe"', "not_found"),
    ],
)
def test_refused_commands(command: str, reason: str) -> None:
    assert check(app(uninstall_command=command)).reason == reason


def test_unquoted_paths_and_missing_files() -> None:
    command = split_command(UNINSTALLER + " /remove", lambda path: path == UNINSTALLER)
    assert command == Command(UNINSTALLER, "/remove")
    assert split_command(UNINSTALLER, lambda _: False) is None
    assert split_command('"unterminated', lambda _: True) is None
    gone = check_uninstall(app(), elevated=False, exists=lambda _: False)
    assert gone.reason == "not_found"


def test_elevated_runs_refuse_user_writable_entries() -> None:
    assert check(app(per_user=True)).allowed
    assert check(app(per_user=True), elevated=True).reason == "elevated_user"
    inside = app(uninstall_command=r'"C:\Users\me\AppData\x\unins.exe"')
    assert check(inside, elevated=True).reason == "elevated_user"
    assert check(app(), elevated=True).allowed


@pytest.mark.parametrize(
    ("code", "status"), [(42, "started"), (5, "cancelled"), (2, "failed"), (None, "failed")]
)
def test_launch_results_are_audited(services: Services, code: int | None, status: str) -> None:
    def launcher(_command: Command) -> int:
        if code is None:
            raise OSError("no")
        return code

    service = AppsService(
        services.db, launcher=launcher, exists=lambda _: True, admin_checker=lambda: False
    )
    assert service.uninstall(app()) == status
    assert services.db.list_audit()[0].result == status


def test_blocked_programs_never_reach_the_launcher(services: Services) -> None:
    started: list[Command] = []
    opened: list[str] = []

    def fail(_uri: str) -> None:
        raise OSError

    service = AppsService(
        services.db,
        launcher=lambda command: started.append(command) or 42,
        opener=opened.append,
        admin_checker=lambda: False,
    )
    assert service.uninstall(app("TidyAI")) == "rule_keep"
    assert not started and services.db.list_audit()[0].result == "blocked"
    assert service.open_windows_settings() and opened == [SETTINGS_URI]
    assert not AppsService(services.db, opener=fail).open_windows_settings()


# -- page -------------------------------------------------------------------------
@pytest.mark.ui
def test_apps_page(qtbot: QtBot, services: Services, monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[Command] = []
    entries = [
        entry("Alpha", EstimatedSize=10, InstallDate="20240101"),
        entry("Zeta", EstimatedSize=999, InstallDate="20260101"),
        entry("Microsoft Edge"),
    ]
    services.apps = AppsService(
        services.db,
        reader=lambda: entries,
        launcher=lambda command: started.append(command) or 42,
        opener=lambda _uri: None,
        admin_checker=lambda: False,
        exists=lambda _: True,
    )
    window = MainWindow(services)
    qtbot.addWidget(window)
    window.resize(1300, 800)
    window.show()
    window.show_page("apps")
    page = window.apps_page
    qtbot.waitUntil(lambda: page._loaded, timeout=3000)
    assert page.visible_apps()[0].name == "Zeta"
    page.sort.setCurrentIndex(1)
    assert page.visible_apps()[0].name == "Alpha"
    page.sort.setCurrentIndex(2)
    assert page.visible_apps()[0].name == "Zeta"
    assert not page.uninstall_button.isEnabled()

    page.select("machine:Microsoft Edge")
    assert not page.uninstall_button.isEnabled() and page.blocked_label.text()
    page.select("machine:Alpha")
    assert page.uninstall_button.isEnabled()
    page.ask("Чи потрібна?")
    qtbot.waitUntil(lambda: not page._asking, timeout=3000)
    assert page.answer_card.isVisible() and page.answer_label.text()

    answer = [0]

    class Box:
        def __init__(self, *_: object) -> None:
            self.yesButton = self.cancelButton = type(
                "Button", (), {"setText": lambda _self, _text: None}
            )()

        def exec(self) -> int:
            return answer[0]

    monkeypatch.setattr("tidyai.ui.pages.apps.MessageBox", Box)
    page.uninstall_current()
    assert not started
    answer[0] = 1
    page.uninstall_current()
    assert len(started) == 1

    entries.pop(0)
    page.on_shown()
    qtbot.waitUntil(lambda: not page._loading, timeout=3000)
    assert page.current is None and len(page.apps) == 2
    page.search.setText("zeta")
    assert page.tree.topLevelItemCount() == 1
    page.open_settings()
    window.retranslate()
    window.resize(900, 700)
