"""Tests for the WMI/PowerShell/registry helpers, SMART and process sampling."""

from __future__ import annotations

import subprocess
import sys
import types
from typing import Any

import pytest

from tidyai.safety import ALLOWED_POWER_PLANS
from tidyai.system import processes, smart, wmi


class FakeRow:
    def __init__(self, **values: Any) -> None:
        self._values = values

    def __getattr__(self, name: str) -> Any:
        if name == "boom":
            raise RuntimeError("broken attribute")
        try:
            return self._values[name]
        except KeyError as exc:
            raise AttributeError(name) from exc


def test_query_wmi_off_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(wmi, "is_windows", lambda: False)
    assert wmi.query_wmi("Win32_Processor", ["Name"]) is None


def test_query_wmi_collects_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str]] = []

    class FakeClient:
        def __init__(self, namespace: str) -> None:
            self.namespace = namespace

        def query(self, statement: str) -> list[FakeRow]:
            calls.append((self.namespace, statement))
            return [FakeRow(Name="CPU", Missing="ignored", boom=None)]

    module = types.ModuleType("wmi")
    module.WMI = FakeClient  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "wmi", module)
    monkeypatch.setattr(wmi, "is_windows", lambda: True)

    rows = wmi.query_wmi("Win32_Processor", ["Name", "Missing", "boom"], namespace="root\\wmi")
    assert rows == [{"Name": "CPU", "Missing": "ignored", "boom": None}]
    assert calls == [("root\\wmi", "SELECT Name, Missing, boom FROM Win32_Processor")]


def test_query_wmi_swallows_client_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    class Broken:
        def __init__(self, namespace: str) -> None:
            raise RuntimeError("no wmi service")

    module = types.ModuleType("wmi")
    module.WMI = Broken  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "wmi", module)
    monkeypatch.setattr(wmi, "is_windows", lambda: True)
    assert wmi.query_wmi("Win32_BIOS", ["Manufacturer"]) is None


def test_powershell_json_parses_output(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    def fake_run(command: list[str], **kwargs: Any) -> Any:
        captured["command"] = command
        captured["kwargs"] = kwargs
        return subprocess.CompletedProcess(command, 0, stdout='{"Name": "PC"}', stderr="")

    monkeypatch.setattr(wmi, "is_windows", lambda: True)
    monkeypatch.setattr(wmi.subprocess, "run", fake_run)
    assert wmi.powershell_json("Get-Thing") == {"Name": "PC"}
    assert "Get-Thing" in captured["command"][-1]
    assert captured["kwargs"]["creationflags"] == wmi.CREATE_NO_WINDOW


def test_powershell_json_handles_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(wmi, "is_windows", lambda: True)

    def raise_oserror(command: list[str], **kwargs: Any) -> Any:
        raise OSError("no powershell")

    monkeypatch.setattr(wmi.subprocess, "run", raise_oserror)
    assert wmi.powershell_json("Get-Thing") is None

    def raise_timeout(command: list[str], **kwargs: Any) -> Any:
        raise subprocess.TimeoutExpired(command, 1)

    monkeypatch.setattr(wmi.subprocess, "run", raise_timeout)
    assert wmi.powershell_json("Get-Thing") is None

    monkeypatch.setattr(
        wmi.subprocess, "run", lambda command, **_: subprocess.CompletedProcess(command, 0)
    )
    assert wmi.powershell_json("Get-Thing") is None

    monkeypatch.setattr(
        wmi.subprocess,
        "run",
        lambda command, **_: subprocess.CompletedProcess(command, 0, stdout="not json"),
    )
    assert wmi.powershell_json("Get-Thing") is None

    monkeypatch.setattr(wmi, "is_windows", lambda: False)
    assert wmi.powershell_json("Get-Thing") is None


def test_registry_value(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeKey:
        def __enter__(self) -> FakeKey:
            return self

        def __exit__(self, *args: object) -> None:
            return None

    fake_winreg = types.ModuleType("winreg")
    fake_winreg.HKEY_LOCAL_MACHINE = "HKLM"  # type: ignore[attr-defined]
    fake_winreg.OpenKey = lambda *_, **__: FakeKey()  # type: ignore[attr-defined]
    fake_winreg.QueryValueEx = lambda *_, **__: (1234, 4)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "winreg", fake_winreg)
    monkeypatch.setattr(wmi, "is_windows", lambda: True)
    assert wmi.registry_value("HKEY_LOCAL_MACHINE", r"SOFTWARE\X", "Value") == "1234"

    def failing_query(handle: Any, name: str) -> Any:
        raise OSError("missing")

    fake_winreg.QueryValueEx = failing_query  # type: ignore[attr-defined]
    assert wmi.registry_value("HKEY_LOCAL_MACHINE", r"SOFTWARE\X", "Value") is None

    monkeypatch.setattr(wmi, "is_windows", lambda: False)
    assert wmi.registry_value("HKEY_LOCAL_MACHINE", r"SOFTWARE\X", "Value") is None


def test_as_list_normalises_payloads() -> None:
    assert wmi.as_list({"a": 1}) == [{"a": 1}]
    assert wmi.as_list([{"a": 1}, "skip", {"b": 2}]) == [{"a": 1}, {"b": 2}]
    assert wmi.as_list(None) == []
    assert wmi.as_list("text") == []


# -- SMART --------------------------------------------------------------
def test_smart_status_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    smart.reset_cache()
    monkeypatch.setattr(
        smart,
        "query_wmi",
        lambda *_, **__: [
            {"InstanceName": "a", "PredictFailure": False},
            {"InstanceName": "b", "PredictFailure": 0},
        ],
    )
    assert smart.smart_overview(refresh=True) == "ok"


def test_smart_status_failing(monkeypatch: pytest.MonkeyPatch) -> None:
    smart.reset_cache()
    monkeypatch.setattr(
        smart,
        "query_wmi",
        lambda *_, **__: [{"PredictFailure": False}, {"PredictFailure": True}],
    )
    assert smart.smart_overview(refresh=True) == "failing"


def test_smart_status_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    smart.reset_cache()
    monkeypatch.setattr(smart, "query_wmi", lambda *_, **__: None)
    assert smart.smart_overview(refresh=True) == "unknown"

    monkeypatch.setattr(smart, "query_wmi", lambda *_, **__: [{"PredictFailure": None}])
    assert smart.smart_overview(refresh=True) == "unknown"


def test_smart_cache_is_reused(monkeypatch: pytest.MonkeyPatch) -> None:
    smart.reset_cache()
    calls: list[str] = []

    def counting_query(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        calls.append("query")
        return [{"PredictFailure": False}]

    now = [100.0]
    monkeypatch.setattr(smart, "query_wmi", counting_query)
    monkeypatch.setattr(smart.time, "monotonic", lambda: now[0])
    assert smart.smart_overview() == "ok"
    now[0] = 200.0
    assert smart.smart_overview() == "ok"
    assert len(calls) == 1
    now[0] = 100.0 + smart._CACHE_TTL_S + 1
    assert smart.smart_overview() == "ok"
    assert len(calls) == 2
    smart.reset_cache()


# -- processes ----------------------------------------------------------
class FakeProcess:
    def __init__(self, info: dict[str, Any]) -> None:
        self.info = info
        self.pid = info.get("pid", 0)


def test_top_processes_aggregates_by_name(monkeypatch: pytest.MonkeyPatch) -> None:
    memory = types.SimpleNamespace(rss=200 * 1024 * 1024)
    small = types.SimpleNamespace(rss=10 * 1024 * 1024)
    fake = [
        FakeProcess({"name": "Chrome", "memory_info": memory, "cpu_percent": 1.5}),
        FakeProcess({"name": " chrome ", "memory_info": small, "cpu_percent": 0.5}),
        FakeProcess({"name": None, "memory_info": None, "cpu_percent": None}),
        FakeProcess({"name": "Spotify", "memory_info": small, "cpu_percent": 2.0}),
    ]
    monkeypatch.setattr(processes.psutil, "process_iter", lambda *_: fake)
    ranked = processes.top_processes(limit=3)
    assert [item.name for item in ranked] == ["Chrome", "Spotify", "unknown"]
    assert ranked[0].ram_mb == 210
    assert ranked[0].instances == 2


def test_top_processes_skips_dead_processes(monkeypatch: pytest.MonkeyPatch) -> None:
    class Dying:
        @property
        def info(self) -> dict[str, Any]:
            raise processes.psutil.NoSuchProcess(1)

    class Denied:
        @property
        def info(self) -> dict[str, Any]:
            raise processes.psutil.AccessDenied(2)

    class Zombie:
        @property
        def info(self) -> dict[str, Any]:
            raise processes.psutil.ZombieProcess(3)

    monkeypatch.setattr(
        processes.psutil,
        "process_iter",
        lambda *_: [Dying(), Denied(), Zombie(), FakeProcess({"name": "Ok"})],
    )
    ranked = processes.top_processes()
    assert [item.name for item in ranked] == ["Ok"]


def test_power_plan_guids_are_lowercase_constants() -> None:
    assert len(ALLOWED_POWER_PLANS) == 3
