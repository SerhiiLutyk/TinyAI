"""Startup discovery tests with a fake registry and Startup folders."""

from __future__ import annotations

import sys
import types
from pathlib import Path
from typing import Any

import pytest

from tidyai.system import startup


def test_startup_id_is_stable() -> None:
    first = startup.startup_id("registry", "HKCU\\Run", "App")
    assert first == startup.startup_id("registry", "HKCU\\Run", "App")
    assert first != startup.startup_id("registry", "HKCU\\Run", "Other")
    assert first.startswith("s_")


def test_estimate_impact() -> None:
    assert startup.estimate_impact("Steam", "") == "high"
    assert startup.estimate_impact("Updater", "") == "medium"
    assert startup.estimate_impact("Notes", "") == "low"


def test_detect_publisher() -> None:
    assert startup.detect_publisher(r"C:\Windows\System32\cmd.exe") == "Microsoft"
    assert startup.detect_publisher(r"C:\Program Files\Microsoft\Teams\teams.exe") == "Microsoft"
    assert startup.detect_publisher(r"C:\Program Files\Acme\app.exe") == "Acme"
    assert startup.detect_publisher(r"C:\Program Files (x86)\Brave\brave.exe") == "Brave"
    assert startup.detect_publisher(r"C:\Users\a\AppData\Local\Tool\tool.exe") == "User app"
    assert startup.detect_publisher(r"D:\Tools\tool.exe") == "Unknown"


def test_make_entry_checks_executable(tmp_path: Path) -> None:
    missing = tmp_path / "gone.exe"
    entry = startup._make_entry(
        name="App",
        command=f'"{missing}" --silent',
        location="HKCU",
        kind="registry",
        scope="user",
        check_exists=True,
    )
    assert entry.executable_exists is False
    assert entry.impact == "low"

    entry = startup._make_entry(
        name="App",
        command="app.exe --silent",
        location="HKCU",
        kind="registry",
        scope="user",
    )
    assert entry.executable_exists is True


class FakeKey:
    def __init__(self, values: list[tuple[str, str]]) -> None:
        self.values = values

    def __enter__(self) -> FakeKey:
        return self

    def __exit__(self, *args: object) -> None:
        return None


def make_fake_winreg(values: dict[tuple[str, str], list[tuple[str, str]]]) -> Any:
    module = types.ModuleType("winreg")
    module.HKEY_CURRENT_USER = "HKCU"  # type: ignore[attr-defined]
    module.HKEY_LOCAL_MACHINE = "HKLM"  # type: ignore[attr-defined]
    module.KEY_READ = 1  # type: ignore[attr-defined]
    module.KEY_WOW64_64KEY = 2  # type: ignore[attr-defined]
    module.KEY_WOW64_32KEY = 4  # type: ignore[attr-defined]

    def open_key(root: str, path: str, reserved: int = 0, access: int = 0) -> FakeKey:
        return FakeKey(values.get((root, path), []))

    def enum_value(key: FakeKey, index: int) -> tuple[str, str, int]:
        if index >= len(key.values):
            raise OSError("no more values")
        name, value = key.values[index]
        return name, value, 1

    module.OpenKey = open_key  # type: ignore[attr-defined]
    module.EnumValue = enum_value  # type: ignore[attr-defined]
    return module


def test_read_registry_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    run_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
    run_once = r"Software\Microsoft\Windows\CurrentVersion\RunOnce"
    values = {
        ("HKCU", run_path): [("Steam", r"C:\Program Files (x86)\Steam\steam.exe")],
        ("HKCU", run_once): [("Once", "once.exe")],
        ("HKLM", run_path): [("Defender", r"C:\Program Files\Microsoft\Defender\msmpeng.exe")],
    }
    monkeypatch.setitem(sys.modules, "winreg", make_fake_winreg(values))
    monkeypatch.setattr(startup, "is_windows", lambda: True)

    entries = startup.read_registry_startup(check_exists=False)
    names = {entry.name for entry in entries}
    assert names == {"Steam", "Once", "Defender"}
    scopes = {entry.scope for entry in entries}
    assert scopes == {"user", "machine"}
    steam = next(entry for entry in entries if entry.name == "Steam")
    assert steam.impact == "high"
    assert steam.publisher == "Steam"


def test_read_registry_startup_off_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(startup, "is_windows", lambda: False)
    assert startup.read_registry_startup() == []


def test_read_registry_startup_tolerates_open_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = make_fake_winreg({})

    def broken_open(*args: Any, **kwargs: Any) -> Any:
        raise OSError("denied")

    fake.OpenKey = broken_open
    monkeypatch.setitem(sys.modules, "winreg", fake)
    monkeypatch.setattr(startup, "is_windows", lambda: True)
    assert startup.read_registry_startup() == []


def test_startup_folders(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    appdata = tmp_path / "Roaming"
    programdata = tmp_path / "ProgramData"
    monkeypatch.setenv("APPDATA", str(appdata))
    monkeypatch.setenv("PROGRAMDATA", str(programdata))
    folders = startup._startup_folders()
    assert folders[0][1] == "user"
    assert folders[1][1] == "machine"

    user_startup = folders[0][0]
    user_startup.mkdir(parents=True)
    (user_startup / "App.lnk").write_text("link", encoding="utf-8")
    (user_startup / "desktop.ini").write_text("ini", encoding="utf-8")
    entries = startup.read_startup_folders()
    assert [entry.name for entry in entries] == ["App"]
    assert entries[0].kind == "startup_folder"

    monkeypatch.delenv("APPDATA")
    monkeypatch.delenv("PROGRAMDATA")
    assert startup._startup_folders() == []


def test_read_startup_folders_skips_unreadable(monkeypatch: pytest.MonkeyPatch) -> None:
    class BrokenFolder:
        def exists(self) -> bool:
            return True

        def iterdir(self) -> Any:
            raise OSError("denied")

    monkeypatch.setattr(startup, "_startup_folders", lambda: [(BrokenFolder(), "user")])
    assert startup.read_startup_folders() == []


def test_read_logon_tasks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(startup, "is_windows", lambda: True)
    monkeypatch.setattr(
        startup,
        "powershell_json",
        lambda *_, **__: [
            {
                "TaskName": "Backup",
                "TaskPath": "\\Custom\\",
                "Author": "Acme",
                "State": "Ready",
            },
            {"TaskName": "", "TaskPath": "\\Ignored\\"},
        ],
    )
    entries = startup.read_logon_tasks()
    assert len(entries) == 1
    assert entries[0].name == "Backup"
    assert entries[0].task_path == "\\Custom\\Backup"
    assert entries[0].publisher == "Acme"
    assert entries[0].enabled

    monkeypatch.setattr(
        startup,
        "powershell_json",
        lambda *_, **__: {"TaskName": "Single", "TaskPath": "\\", "State": "Disabled"},
    )
    single = startup.read_logon_tasks()
    assert single[0].enabled is False

    monkeypatch.setattr(startup, "powershell_json", lambda *_, **__: None)
    assert startup.read_logon_tasks() == []

    monkeypatch.setattr(startup, "is_windows", lambda: False)
    assert startup.read_logon_tasks() == []


def test_collect_startup_entries_deduplicates(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    folder_entry = startup._make_entry(
        name="Duplicate",
        command="dup.exe",
        location="same",
        kind="registry",
        scope="user",
        check_exists=False,
    )
    machine_entry = startup._make_entry(
        name="Zeta",
        command="zeta.exe",
        location="machine",
        kind="registry",
        scope="machine",
        check_exists=False,
    )
    monkeypatch.setattr(startup, "read_registry_startup", lambda **_: [folder_entry, machine_entry])
    monkeypatch.setattr(startup, "read_startup_folders", lambda: [folder_entry])
    monkeypatch.setattr(startup, "read_logon_tasks", lambda: [])

    entries = startup.collect_startup_entries()
    assert [entry.name for entry in entries] == ["Duplicate", "Zeta"]
    assert startup.startup_count(entries) == 2

    monkeypatch.setattr(startup, "collect_startup_entries", lambda: entries)
    assert startup.startup_count() == 2


def test_collect_startup_entries_survives_task_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(startup, "read_registry_startup", lambda **_: [])
    monkeypatch.setattr(startup, "read_startup_folders", lambda: [])

    def explode() -> list[startup.StartupEntry]:
        raise RuntimeError("powershell gone")

    monkeypatch.setattr(startup, "read_logon_tasks", explode)
    assert startup.collect_startup_entries() == []
