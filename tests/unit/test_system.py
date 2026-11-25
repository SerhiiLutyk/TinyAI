from __future__ import annotations

import subprocess
from datetime import UTC, datetime

from tidyai.system.hardware import format_uptime, media_type, parse_bios_date
from tidyai.system.health import _band_for, compute_health
from tidyai.system.models import (
    CPUInfo,
    DiskInfo,
    GPUInfo,
    MemoryInfo,
    OSInfo,
    SystemSnapshot,
)
from tidyai.system.power import (
    KNOWN_PLANS,
    get_active_plan,
    parse_active_plan,
    parse_plan_list,
    set_active_plan,
)
from tidyai.system.startup import (
    detect_publisher,
    estimate_impact,
    startup_id,
)


def make_snapshot(
    *,
    free_pct: float = 40.0,
    ram_usage: float = 40.0,
    smart: str = "ok",
    disks: int = 1,
) -> SystemSnapshot:
    total = 500 * 1024**3
    return SystemSnapshot(
        cpu=CPUInfo(model="Test CPU", physical_cores=4, logical_cores=8, usage_pct=10),
        memory=MemoryInfo(
            total_bytes=16 * 1024**3,
            used_bytes=int(16 * 1024**3 * ram_usage / 100),
            available_bytes=int(16 * 1024**3 * (100 - ram_usage) / 100),
            usage_pct=ram_usage,
        ),
        gpus=[GPUInfo(name="Test GPU", vram_mb=4096)],
        disks=[
            DiskInfo(
                device=f"{chr(67 + index)}:",
                label=chr(67 + index),
                model="Test Disk",
                media_type="NVMe",
                total_bytes=total,
                free_bytes=int(total * free_pct / 100),
                file_system="NTFS",
                smart=smart,  # type: ignore[arg-type]
            )
            for index in range(disks)
        ],
        os=OSInfo(name="Windows 11", version="23H2", build="22631.4317"),
        collected_at=datetime.now(UTC),
    )


def test_perfect_health_score() -> None:
    report = compute_health(make_snapshot(), startup_count=3, junk_bytes=0)
    assert report.score == 100
    assert report.band == "excellent"
    assert len(report.components) == 5
    assert report.notes == []


def test_low_disk_space_lowers_score() -> None:
    report = compute_health(make_snapshot(free_pct=3), startup_count=3, junk_bytes=0)
    disk = report.component("disk")
    assert disk is not None
    assert disk.score == 2
    assert disk.status == "bad"
    assert report.score < 80
    assert any("almost full" in note for note in report.notes)


def test_ram_pressure_and_startup_count() -> None:
    report = compute_health(make_snapshot(ram_usage=97), startup_count=25, junk_bytes=0)
    ram = report.component("ram")
    startup = report.component("startup")
    assert ram is not None and ram.score == 0
    assert startup is not None and startup.score == 0
    assert report.score <= 65
    assert report.band in {"fair", "poor"}


def test_junk_component_thresholds() -> None:
    total = 500 * 1024**3
    cases = {
        0: 20,
        int(total * 0.02): 15,
        int(total * 0.04): 10,
        int(total * 0.08): 5,
        int(total * 0.2): 0,
    }
    for junk, expected in cases.items():
        report = compute_health(make_snapshot(), startup_count=1, junk_bytes=junk)
        junk_component = report.component("junk")
        assert junk_component is not None
        assert junk_component.score == expected


def test_junk_unknown_is_neutral() -> None:
    report = compute_health(make_snapshot(), startup_count=1, junk_bytes=None)
    junk_component = report.component("junk")
    assert junk_component is not None
    assert junk_component.score == 15
    assert junk_component.status == "unknown"


def test_smart_failure_dominates() -> None:
    report = compute_health(make_snapshot(smart="failing"), startup_count=1, junk_bytes=0)
    smart = report.component("smart")
    assert smart is not None
    assert smart.score == 0
    assert report.band != "excellent"
    assert any("imminent" in note for note in report.notes)


def test_no_disks_degrades_gracefully() -> None:
    snapshot = make_snapshot(disks=0)
    report = compute_health(snapshot, startup_count=1, junk_bytes=None)
    disk = report.component("disk")
    assert disk is not None
    assert disk.status == "unknown"
    assert 0 <= report.score <= 100


def test_health_band_boundaries() -> None:
    assert _band_for(85) == "excellent"
    assert _band_for(84) == "good"
    assert _band_for(70) == "good"
    assert _band_for(69) == "fair"
    assert _band_for(45) == "fair"
    assert _band_for(44) == "poor"


def test_live_metrics_update_copy() -> None:
    snapshot = make_snapshot(free_pct=50)
    updated = snapshot.with_live_metrics(
        cpu_usage=42.5,
        memory_used=8 * 1024**3,
        free_by_device={"C:": 123},
        uptime_seconds=7200,
    )
    assert updated.cpu.usage_pct == 42.5
    assert updated.memory.usage_pct == 50.0
    assert updated.disks[0].free_bytes == 123
    assert updated.os.uptime_seconds == 7200
    # Original must stay untouched.
    assert snapshot.cpu.usage_pct == 10


def test_media_type_mapping() -> None:
    assert media_type(4, 11) == "SSD"
    assert media_type(3, 11) == "HDD"
    assert media_type(None, 17) == "NVMe"
    assert media_type("SSD", None) == "SSD"
    assert media_type("Hard Disk", None) == "HDD"
    assert media_type("NVMe", None, "Samsung 990") == "NVMe"
    assert media_type("Unknown", None) == "Unknown"


def test_bios_date_and_uptime_formatting() -> None:
    assert parse_bios_date("20240115000000.000000+000") == "2024-01-15"
    assert parse_bios_date("nonsense") == "nonsense"
    assert format_uptime(30) == "0 min"
    assert format_uptime(3700) == "1 h 1 min"
    assert format_uptime(90000) == "1 d 1 h"


def test_startup_helpers() -> None:
    assert estimate_impact("Steam", r"C:\Program Files\Steam\steam.exe") == "high"
    assert estimate_impact("Updater", r"C:\App\updater.exe") == "medium"
    assert estimate_impact("Foo", r"C:\Tools\foo.exe") == "low"
    assert detect_publisher(r"C:\Windows\System32\rundll32.exe") == "Microsoft"
    assert detect_publisher(r"C:\Program Files\Google\Chrome\chrome.exe") == "Google"
    assert detect_publisher(r"C:\Users\a\AppData\Local\App\app.exe") == "User app"
    assert detect_publisher(r"C:\Tools\foo.exe") == "Unknown"
    assert startup_id("registry", "HKCU\\Run", "A") == startup_id("registry", "HKCU\\Run", "A")
    assert startup_id("registry", "HKCU\\Run", "A") != startup_id("registry", "HKCU\\Run", "B")


POWERCFG_ACTIVE = """
Power Scheme GUID: 381b4222-f694-41f0-9685-ff5bb260df2e  (Balanced) *
"""

POWERCFG_LIST = """
Existing Power Schemes (* Active)
-----------------------------------
Power Scheme GUID: 381b4222-f694-41f0-9685-ff5bb260df2e  (Balanced) *
Power Scheme GUID: 8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c  (High performance)
Power Scheme GUID: a1841308-3541-4fab-bc81-f71556f20b4a  (Power saver)
"""

POWERCFG_LOCALIZED = """
Схема живлення GUID: 8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c  (Висока продуктивність)
"""


def test_parse_active_plan() -> None:
    plan = parse_active_plan(POWERCFG_ACTIVE)
    assert plan is not None
    assert plan.guid == KNOWN_PLANS["balanced"]
    assert plan.key == "balanced"
    assert plan.is_active is True
    assert plan.known is True


def test_parse_localized_active_plan() -> None:
    plan = parse_active_plan(POWERCFG_LOCALIZED)
    assert plan is not None
    assert plan.key == "high_performance"
    assert plan.name == "Висока продуктивність"


def test_parse_plan_list() -> None:
    plans = parse_plan_list(POWERCFG_LIST)
    assert len(plans) == 3
    assert plans[0].is_active
    assert plans[0].key == "balanced"
    assert plans[1].key == "high_performance"


def test_parse_malformed_output() -> None:
    assert parse_active_plan("") is None
    assert parse_active_plan("no guid here") is None
    assert parse_plan_list("") == []


def test_get_active_plan_with_fake_runner() -> None:
    def runner(command: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 0, POWERCFG_ACTIVE, "")

    plan = get_active_plan(runner)
    assert plan is not None
    assert plan.guid == KNOWN_PLANS["balanced"]


def test_set_active_plan_rejects_unknown_guid() -> None:
    ok, message = set_active_plan("00000000-0000-0000-0000-000000000000")
    assert ok is False
    assert "disallowed" in message


def test_set_active_plan_invokes_powercfg() -> None:
    seen: list[list[str]] = []

    def runner(command: list[str]) -> subprocess.CompletedProcess[str]:
        seen.append(list(command))
        return subprocess.CompletedProcess(command, 0, "", "")

    ok, _ = set_active_plan(KNOWN_PLANS["balanced"], runner)
    assert ok
    assert seen[0][0] == "powercfg"
    assert seen[0][1] == "/setactive"


def test_set_active_plan_handles_runner_failure() -> None:
    def runner(command: list[str]) -> None:
        return None

    ok, message = set_active_plan(KNOWN_PLANS["balanced"], runner)  # type: ignore[arg-type]
    assert ok is False
    assert "started" in message


def test_localised_powercfg_output_is_parsed() -> None:
    output = (
        "GUID схемы питания: 381b4222-f694-41f0-9685-ff5bb260df2e  (Сбалансированная) *\n"
        "GUID схемы питания: a1841308-3541-4fab-bc81-f71556f20b4a  (Экономия энергии)"
    )
    plans = parse_plan_list(output)
    assert [plan.key for plan in plans] == ["balanced", "power_saver"]
    assert plans[0].is_active
