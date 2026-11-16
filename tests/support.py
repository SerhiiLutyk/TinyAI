"""Shared test doubles (no production imports of test helpers)."""

from __future__ import annotations

from datetime import UTC, datetime

from tidyai.system.models import (
    CPUInfo,
    DiskInfo,
    GPUInfo,
    MemoryInfo,
    MotherboardInfo,
    OSInfo,
    SystemSnapshot,
)
from tidyai.system.startup import StartupEntry


def make_snapshot(
    *,
    free_pct: float = 42.0,
    ram_usage: float = 38.0,
    smart: str = "ok",
    disks: int = 1,
) -> SystemSnapshot:
    total = 512 * 1024**3
    return SystemSnapshot(
        cpu=CPUInfo(
            model="AMD Ryzen 7 5800X 8-Core Processor",
            physical_cores=8,
            logical_cores=16,
            base_clock_mhz=3800,
            boost_clock_mhz=4700,
            usage_pct=12.0,
        ),
        memory=MemoryInfo(
            total_bytes=16 * 1024**3,
            used_bytes=int(16 * 1024**3 * ram_usage / 100),
            available_bytes=int(16 * 1024**3 * (100 - ram_usage) / 100),
            usage_pct=ram_usage,
            speed_mhz=3200,
        ),
        gpus=[GPUInfo(name="NVIDIA GeForce RTX 3070", vram_mb=8192, driver_version="566.03")],
        disks=[
            DiskInfo(
                device=f"{chr(67 + index)}:",
                label=chr(67 + index),
                model="Samsung SSD 980 PRO 500GB",
                media_type="NVMe",
                total_bytes=total,
                free_bytes=int(total * free_pct / 100),
                file_system="NTFS",
                smart=smart,  # type: ignore[arg-type]
            )
            for index in range(disks)
        ],
        os=OSInfo(
            name="Windows 11",
            version="23H2",
            build="22631.4317",
            architecture="AMD64",
            hostname="TEST-PC",
            uptime_seconds=7200,
        ),
        motherboard=MotherboardInfo(
            manufacturer="ASUS",
            product="ROG STRIX B550-F",
            bios_vendor="American Megatrends",
            bios_version="2803",
            bios_date="2023-04-01",
        ),
        collected_at=datetime.now(UTC),
    )


class FakeCollector:
    """Fast, deterministic replacement for SystemInfoCollector."""

    def __init__(self, snapshot: SystemSnapshot | None = None) -> None:
        self.snapshot = snapshot or make_snapshot()
        self.io_rates = (0.0, 0.0)

    def collect_static(self, *, refresh: bool = False) -> SystemSnapshot:
        return self.snapshot

    def collect(self) -> SystemSnapshot:
        return self.snapshot

    def refresh_live(self, snapshot: SystemSnapshot | None = None) -> SystemSnapshot:
        base = snapshot or self.snapshot
        return base.with_live_metrics(
            cpu_usage=15.0,
            memory_used=base.memory.used_bytes,
            free_by_device={disk.device: disk.free_bytes for disk in base.disks},
            uptime_seconds=7300,
        )

    def disk_io_rates(self) -> tuple[float, float]:
        return self.io_rates


def fake_startup_entries(count: int = 4) -> list[StartupEntry]:
    return [
        StartupEntry(
            id=f"s_{index:010d}",
            name=f"Entry {index}",
            command=r"C:\Program Files\App\app.exe",
            location=r"HKCU\Software\Microsoft\Windows\CurrentVersion\Run",
            kind="registry",
            scope="user",
            impact="medium",
            publisher="App",
            hkey="HKCU",
            value_name=f"Entry {index}",
        )
        for index in range(count)
    ]


def fake_startup_loader(*args: object, **kwargs: object) -> list[StartupEntry]:
    return fake_startup_entries()
