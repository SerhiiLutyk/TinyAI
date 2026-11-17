"""Hardware collector tests with fake WMI/psutil layers (no real hardware)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tidyai.system import hardware
from tidyai.system.hardware import (
    SystemInfoCollector,
    format_uptime,
    media_type,
    parse_bios_date,
    user_downloads_dir,
)


class FakePsutil:
    """Minimal psutil stand-in exposing only what the collector uses."""

    def __init__(self) -> None:
        self.cpu_percent_value = 12.5
        self.cpu_total = 0
        self.freq = SimpleNamespace(current=3900.0, max=4400.0)
        self.memory = SimpleNamespace(total=16 * 1024**3, available=8 * 1024**3)
        self.boot = 1000.0
        self.io = SimpleNamespace(read_bytes=100, write_bytes=200)
        self.partitions: list[Any] = []
        self.usage: dict[str, Any] = {}
        self.cpu_percent_error = False

    def cpu_percent(self, interval: float | None = None) -> float:
        if self.cpu_percent_error:
            raise RuntimeError("cpu")
        return self.cpu_percent_value

    def cpu_count(self, logical: bool = True) -> int:
        return 16 if logical else 8

    def cpu_freq(self) -> Any:
        return self.freq

    def virtual_memory(self) -> Any:
        return self.memory

    def boot_time(self) -> float:
        return self.boot

    def disk_io_counters(self) -> Any:
        return self.io

    def disk_partitions(self, all: bool = False) -> list[Any]:
        return self.partitions

    def disk_usage(self, mountpoint: str) -> Any:
        if mountpoint not in self.usage:
            raise PermissionError(mountpoint)
        return self.usage[mountpoint]


@pytest.fixture
def fake_psutil(monkeypatch: pytest.MonkeyPatch) -> FakePsutil:
    fake = FakePsutil()
    monkeypatch.setattr(hardware, "psutil", fake)
    monkeypatch.setattr(hardware.time, "time", lambda: 5000.0)
    monkeypatch.setattr(hardware.time, "monotonic", lambda: 100.0)
    return fake


def test_media_type_mapping() -> None:
    assert media_type(0, 17, "Samsung") == "NVMe"
    assert media_type(0, 11, "NVMe SSD") == "NVMe"
    assert media_type(4, 0, "") == "SSD"
    assert media_type("SSD", 0, "") == "SSD"
    assert media_type(3, 0, "") == "HDD"
    assert media_type("Hard Disk Drive", 0, "") == "HDD"
    assert media_type("NVMe", 0, "") == "NVMe"
    assert media_type("SCM", 0, "") == "SSD"
    assert media_type(0, 0, "USB stick") == "Unknown"


def test_parse_bios_date() -> None:
    assert parse_bios_date("20230401120000.000000+000") == "2023-04-01"
    assert parse_bios_date("unknown") == "unknown"
    assert parse_bios_date(None) == ""


def test_volume_labels_and_letters() -> None:
    assert hardware._volume_label("C:\\") == "C"
    assert hardware._volume_label("D:/") == "D"
    assert hardware._device_from_letter(ord("E")) == "E:"
    assert hardware._device_from_letter("F:") == "F:"


def test_format_uptime() -> None:
    assert format_uptime(0) == "0 min"
    assert format_uptime(90) == "1 min"
    assert format_uptime(3 * 3600 + 5 * 60) == "3 h 5 min"
    assert format_uptime(2 * 86400 + 4 * 3600) == "2 d 4 h"


def test_user_downloads_dir(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("USERPROFILE", r"C:\Users\tester")
    assert user_downloads_dir() == Path(r"C:\Users\tester\Downloads")
    monkeypatch.delenv("USERPROFILE", raising=False)
    assert user_downloads_dir().name == "Downloads"


def test_registry_cpu_helpers(monkeypatch: pytest.MonkeyPatch) -> None:
    values = {
        "ProcessorNameString": "  Intel   Core   i5  ",
        "~MHz": "2500",
    }
    monkeypatch.setattr(hardware, "registry_value", lambda _root, _path, name: values.get(name))
    assert hardware._registry_cpu_name() == "Intel Core i5"
    assert hardware._registry_cpu_base_mhz() == 2500

    values["~MHz"] = "not-a-number"
    assert hardware._registry_cpu_base_mhz() == 0
    values["~MHz"] = None
    assert hardware._registry_cpu_base_mhz() == 0


def test_registry_gpu_entries_off_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hardware, "is_windows", lambda: False)
    assert hardware._registry_gpu_entries() == []


def test_collect_static_uses_wmi_and_caches(
    fake_psutil: FakePsutil, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = {
        "Win32_Processor": [
            {
                "Name": "Intel Core i5-12400F",
                "NumberOfCores": 6,
                "NumberOfLogicalProcessors": 12,
                "MaxClockSpeed": 4400,
                "CurrentClockSpeed": 2500,
            }
        ],
        "Win32_PhysicalMemory": [{"Speed": 3200}],
        "Win32_VideoController": [
            {
                "Name": "NVIDIA GeForce RTX 3060",
                "AdapterRAM": 4293918720,
                "DriverVersion": "566.03",
                "AdapterCompatibility": "NVIDIA",
            }
        ],
        "Win32_BaseBoard": [{"Manufacturer": "ASUS", "Product": "PRIME B660"}],
        "Win32_BIOS": [
            {"Manufacturer": "AMI", "SMBIOSBIOSVersion": "2803", "ReleaseDate": "20230101"}
        ],
        "Win32_DiskDrive": [],
        "MSFT_Partition": [],
        "MSFT_PhysicalDisk": [],
    }

    def fake_query(name: str, fields: list[str], namespace: str = "root\\cimv2") -> Any:
        return rows.get(name, [])

    monkeypatch.setattr(hardware, "query_wmi", fake_query)
    monkeypatch.setattr(hardware, "registry_value", lambda *_: None)
    monkeypatch.setattr(
        hardware,
        "smart_overview",
        lambda: "ok",
    )

    collector = SystemInfoCollector()
    snapshot = collector.collect_static()
    assert snapshot.cpu.model == "Intel Core i5-12400F"
    assert snapshot.cpu.physical_cores == 6
    assert snapshot.cpu.logical_cores == 12
    assert snapshot.memory.speed_mhz == 3200
    assert snapshot.gpus[0].name.startswith("NVIDIA")
    assert snapshot.motherboard.manufacturer == "ASUS"
    assert snapshot.motherboard.bios_date == "2023-01-01"
    assert collector.static_info is snapshot
    assert collector.collect_static() is snapshot

    refreshed = collector.collect_static(refresh=True)
    assert refreshed is not snapshot


def test_collect_cpu_without_wmi_records_warning(
    fake_psutil: FakePsutil, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hardware, "query_wmi", lambda *_, **__: [])
    monkeypatch.setattr(hardware, "registry_value", lambda *_: None)
    monkeypatch.setattr(hardware.platform, "processor", lambda: "Generic CPU")
    warnings: list[str] = []
    cpu = SystemInfoCollector()._collect_cpu(warnings)
    assert cpu.model == "Generic CPU"
    assert cpu.boost_clock_mhz == 4400
    assert warnings


def test_collect_cpu_tolerates_frequency_failure(
    fake_psutil: FakePsutil, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hardware, "query_wmi", lambda *_, **__: [])

    def explode() -> Any:
        raise RuntimeError("no freq")

    monkeypatch.setattr(fake_psutil, "cpu_freq", explode)
    cpu = SystemInfoCollector()._collect_cpu([])
    assert cpu.base_clock_mhz >= 0


def test_collect_memory_with_and_without_wmi(
    fake_psutil: FakePsutil, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hardware, "query_wmi", lambda *_, **__: [{"ConfiguredClockSpeed": 2933}])
    memory = SystemInfoCollector()._collect_memory([])
    assert memory.speed_mhz == 2933
    assert memory.usage_pct == 50.0

    monkeypatch.setattr(hardware, "query_wmi", lambda *_, **__: [])
    assert SystemInfoCollector()._collect_memory([]).speed_mhz == 0


def test_collect_gpus_falls_back_to_powershell(
    fake_psutil: FakePsutil, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hardware, "query_wmi", lambda *_, **__: None)
    monkeypatch.setattr(
        hardware,
        "powershell_json",
        lambda _script: {
            "Name": "AMD Radeon RX 6800",
            "AdapterRAM": "not-a-number",
            "DriverVersion": "",
            "AdapterCompatibility": "AMD",
        },
    )
    monkeypatch.setattr(hardware, "_registry_gpu_entries", lambda: [])
    gpus = SystemInfoCollector()._collect_gpus([])
    assert len(gpus) == 1
    assert gpus[0].name == "AMD Radeon RX 6800"
    assert gpus[0].vram_mb == 0
    assert gpus[0].vendor == "AMD"


def test_collect_gpus_prefers_registry_vram(
    fake_psutil: FakePsutil, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        hardware,
        "query_wmi",
        lambda *_, **__: [{"Name": "NVIDIA GeForce RTX 4090", "AdapterRAM": 0}],
    )
    monkeypatch.setattr(
        hardware,
        "_registry_gpu_entries",
        lambda: [
            {"desc": "nvidia geforce rtx 4090", "driver": "999.1", "vram_bytes": 24 * 1024**3}
        ],
    )
    gpus = SystemInfoCollector()._collect_gpus([])
    assert gpus[0].vram_mb == 24 * 1024
    assert gpus[0].driver_version == "999.1"


def test_collect_gpus_without_data_adds_warning(
    fake_psutil: FakePsutil, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hardware, "query_wmi", lambda *_, **__: [])
    warnings: list[str] = []
    assert SystemInfoCollector()._collect_gpus(warnings) == []
    assert warnings


def test_collect_os_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    values = {
        "ProductName": "Windows 10 Pro",
        "DisplayVersion": "24H2",
        "CurrentBuildNumber": "22631",
        "UBR": "4317",
    }
    monkeypatch.setattr(hardware, "is_windows", lambda: True)
    monkeypatch.setattr(hardware, "registry_value", lambda _root, _path, name: values.get(name))
    info = SystemInfoCollector()._collect_os([])
    assert info.name == "Windows 11"
    assert info.build == "22631.4317"
    assert info.version == "24H2"


def test_collect_os_windows_older_build(monkeypatch: pytest.MonkeyPatch) -> None:
    values = {"ProductName": "Windows 10 Pro", "DisplayVersion": ""}
    monkeypatch.setattr(hardware, "is_windows", lambda: True)
    monkeypatch.setattr(hardware, "registry_value", lambda _root, _path, name: values.get(name))
    warnings: list[str] = []
    info = SystemInfoCollector()._collect_os(warnings)
    assert info.name == "Windows 10 Pro"
    assert warnings


def test_collect_os_other_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hardware, "is_windows", lambda: False)
    info = SystemInfoCollector()._collect_os([])
    assert info.name.startswith(hardware.platform.system())
    assert info.version


def test_collect_motherboard_fallbacks(
    fake_psutil: FakePsutil, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hardware, "query_wmi", lambda *_, **__: [])
    monkeypatch.setattr(hardware, "powershell_json", lambda _script: None)
    warnings: list[str] = []
    board = SystemInfoCollector()._collect_motherboard(warnings)
    assert board.manufacturer == ""
    assert warnings


def test_physical_disk_map(fake_psutil: FakePsutil, monkeypatch: pytest.MonkeyPatch) -> None:
    rows = {
        "MSFT_Partition": [
            {"DiskNumber": 0, "DriveLetter": ord("C")},
            {"DiskNumber": 1, "DriveLetter": None},
            {"DiskNumber": 7, "DriveLetter": ord("X")},
        ],
        "MSFT_PhysicalDisk": [
            {"DeviceId": "0", "FriendlyName": "Samsung 980 PRO"},
            {"DeviceId": "1", "FriendlyName": "WD Blue"},
        ],
    }
    monkeypatch.setattr(hardware, "query_wmi", lambda name, *_, **__: rows.get(name, []))
    mapping = SystemInfoCollector()._physical_disk_map()
    assert mapping["C:"]["FriendlyName"] == "Samsung 980 PRO"
    assert "X:" not in mapping

    monkeypatch.setattr(hardware, "query_wmi", lambda *_, **__: [])
    assert SystemInfoCollector()._physical_disk_map() == {}


def test_collect_disks_with_physical_details(
    fake_psutil: FakePsutil, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        SystemInfoCollector,
        "_physical_disk_map",
        lambda _self: {"C:": {"FriendlyName": "Samsung 980", "MediaType": 4, "BusType": 17}},
    )
    fake_psutil.partitions = [
        SimpleNamespace(device="C:\\", mountpoint="C:\\", fstype="NTFS", opts="rw,fixed"),
        SimpleNamespace(device="D:\\", mountpoint="D:\\", fstype="", opts=""),
        SimpleNamespace(device="E:\\", mountpoint="E:\\", fstype="CDFS", opts="cdrom"),
    ]
    fake_psutil.usage = {"C:\\": SimpleNamespace(total=512 * 1024**3, free=256 * 1024**3)}
    disks = SystemInfoCollector()._collect_disks("ok", [])
    assert len(disks) == 1
    disk = disks[0]
    assert disk.device == "C:"
    assert disk.media_type == "NVMe"
    assert disk.smart == "ok"


def test_collect_disks_uses_fallback_models(
    fake_psutil: FakePsutil, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(SystemInfoCollector, "_physical_disk_map", lambda _self: {})
    monkeypatch.setattr(
        hardware,
        "query_wmi",
        lambda *_, **__: [{"Model": "Generic SSD", "InterfaceType": "SATA"}],
    )
    fake_psutil.partitions = [
        SimpleNamespace(device="C:\\", mountpoint="C:\\", fstype="NTFS", opts="rw,fixed")
    ]
    fake_psutil.usage = {"C:\\": SimpleNamespace(total=100, free=40)}
    warnings: list[str] = []
    disks = SystemInfoCollector()._collect_disks("warning", warnings)
    assert disks[0].model == "Generic SSD"
    assert disks[0].media_type == "Unknown"
    assert warnings


def test_collect_disks_marks_unhealthy_smart(
    fake_psutil: FakePsutil, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        SystemInfoCollector,
        "_physical_disk_map",
        lambda _self: {"C:": {"FriendlyName": "Disk", "HealthStatus": "Unhealthy"}},
    )
    fake_psutil.partitions = [
        SimpleNamespace(device="C:\\", mountpoint="C:\\", fstype="NTFS", opts="rw,fixed")
    ]
    fake_psutil.usage = {"C:\\": SimpleNamespace(total=100, free=40)}
    assert SystemInfoCollector()._collect_disks("ok", [])[0].smart == "failing"


def test_refresh_live_and_collect(fake_psutil: FakePsutil, monkeypatch: pytest.MonkeyPatch) -> None:
    collector = SystemInfoCollector()
    base = collector.collect_static()
    fake_psutil.usage = {"C:\\": SimpleNamespace(free=123)}
    refreshed = collector.refresh_live(base)
    assert refreshed.cpu.usage_pct == 12.5
    assert refreshed.os.uptime_seconds == 4000.0
    assert collector.collect().cpu.usage_pct == 12.5


def test_disk_io_rates(fake_psutil: FakePsutil, monkeypatch: pytest.MonkeyPatch) -> None:
    collector = SystemInfoCollector()
    fake_psutil.io = SimpleNamespace(read_bytes=1100, write_bytes=2200)
    read_rate, write_rate = collector.disk_io_rates()
    assert read_rate > 0
    assert write_rate > 0

    fake_psutil.io = None
    assert collector.disk_io_rates() == (0.0, 0.0)


def test_cpu_and_uptime_errors(fake_psutil: FakePsutil) -> None:
    fake_psutil.cpu_percent_error = True

    def broken_boot() -> float:
        raise RuntimeError("boot")

    fake_psutil.boot_time = broken_boot  # type: ignore[method-assign]
    assert SystemInfoCollector.cpu_usage() == 0.0
    assert SystemInfoCollector.uptime_seconds() == 0.0
