"""Typed models for hardware and operating-system facts.

Every field has a safe default so that a partial failure of WMI, PowerShell or
psutil degrades to "N/A" instead of crashing the UI.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

SmartStatus = Literal["ok", "warning", "failing", "unknown"]
DiskMediaType = Literal["NVMe", "SSD", "HDD", "Unknown"]
HealthBand = Literal["excellent", "good", "fair", "poor"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore")


class CPUInfo(_Model):
    model: str = "N/A"
    physical_cores: int = 0
    logical_cores: int = 0
    base_clock_mhz: int = 0
    boost_clock_mhz: int = 0
    usage_pct: float = 0.0
    per_core_pct: list[float] = Field(default_factory=list)


class MemoryInfo(_Model):
    total_bytes: int = 0
    used_bytes: int = 0
    available_bytes: int = 0
    usage_pct: float = 0.0
    speed_mhz: int = 0

    @property
    def total_gb(self) -> float:
        return round(self.total_bytes / 1024**3, 1)


class GPUInfo(_Model):
    name: str = "N/A"
    vram_mb: int = 0
    driver_version: str = ""
    vendor: str = ""


class DiskInfo(_Model):
    device: str = ""
    label: str = ""
    model: str = "N/A"
    media_type: DiskMediaType = "Unknown"
    total_bytes: int = 0
    free_bytes: int = 0
    file_system: str = ""
    smart: SmartStatus = "unknown"

    @property
    def used_bytes(self) -> int:
        return max(0, self.total_bytes - self.free_bytes)

    @property
    def free_pct(self) -> float:
        if self.total_bytes <= 0:
            return 0.0
        return round(100.0 * self.free_bytes / self.total_bytes, 1)


class OSInfo(_Model):
    name: str = "Windows"
    version: str = ""
    build: str = ""
    architecture: str = ""
    hostname: str = ""
    uptime_seconds: float = 0.0


class MotherboardInfo(_Model):
    manufacturer: str = ""
    product: str = ""
    bios_vendor: str = ""
    bios_version: str = ""
    bios_date: str = ""


class SystemSnapshot(_Model):
    cpu: CPUInfo = Field(default_factory=CPUInfo)
    memory: MemoryInfo = Field(default_factory=MemoryInfo)
    gpus: list[GPUInfo] = Field(default_factory=list)
    disks: list[DiskInfo] = Field(default_factory=list)
    os: OSInfo = Field(default_factory=OSInfo)
    motherboard: MotherboardInfo = Field(default_factory=MotherboardInfo)
    collected_at: datetime = Field(default_factory=datetime.now)
    warnings: list[str] = Field(default_factory=list)

    @property
    def primary_gpu(self) -> GPUInfo:
        if not self.gpus:
            return GPUInfo()
        # Prefer a discrete GPU when a laptop exposes both.
        for gpu in self.gpus:
            name = gpu.name.lower()
            if any(tag in name for tag in ("nvidia", "radeon", "rx ", "rtx", "arc ")):
                return gpu
        return self.gpus[0]

    @property
    def total_disk_bytes(self) -> int:
        return sum(disk.total_bytes for disk in self.disks)

    @property
    def total_free_bytes(self) -> int:
        return sum(disk.free_bytes for disk in self.disks)

    def with_live_metrics(
        self,
        *,
        cpu_usage: float,
        memory_used: int,
        free_by_device: dict[str, int],
        uptime_seconds: float,
    ) -> SystemSnapshot:
        """Return a copy with volatile fields refreshed (static facts cached)."""
        memory_total = self.memory.total_bytes
        available = max(0, memory_total - memory_used)
        memory_usage = round(100.0 * memory_used / memory_total, 1) if memory_total else 0.0
        disks = [
            disk.model_copy(update={"free_bytes": free_by_device.get(disk.device, disk.free_bytes)})
            for disk in self.disks
        ]
        return self.model_copy(
            update={
                "cpu": self.cpu.model_copy(update={"usage_pct": round(cpu_usage, 1)}),
                "memory": self.memory.model_copy(
                    update={
                        "used_bytes": memory_used,
                        "available_bytes": available,
                        "usage_pct": memory_usage,
                    }
                ),
                "disks": disks,
                "os": self.os.model_copy(update={"uptime_seconds": uptime_seconds}),
            }
        )
