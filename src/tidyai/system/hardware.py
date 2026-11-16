"""Hardware and OS collection with layered fallbacks.

Primary sources are psutil (always available) and WMI (``wmi`` package, Windows
only).  When a WMI query fails, the collector falls back to one batched
PowerShell/CIM call, then to safe defaults.  Collection never raises: partial
results are returned together with human-readable warnings.

Static facts (model names, capacities) are cached; volatile values (CPU load,
free memory, uptime) are refreshed by the dashboard every second through
:meth:`SystemInfoCollector.refresh_live`.
"""

from __future__ import annotations

import os
import platform
import socket
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psutil
from loguru import logger

from tidyai.core.utils import is_windows
from tidyai.system.models import (
    CPUInfo,
    DiskInfo,
    DiskMediaType,
    GPUInfo,
    MemoryInfo,
    MotherboardInfo,
    OSInfo,
    SmartStatus,
    SystemSnapshot,
)
from tidyai.system.smart import smart_overview
from tidyai.system.wmi import as_list, powershell_json, query_wmi, registry_value


def _registry_cpu_name() -> str:
    value = registry_value(
        "HKEY_LOCAL_MACHINE",
        r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
        "ProcessorNameString",
    )
    return " ".join(value.split()) if value else ""


def _registry_cpu_base_mhz() -> int:
    value = registry_value(
        "HKEY_LOCAL_MACHINE",
        r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
        "~MHz",
    )
    try:
        return int(value) if value else 0
    except ValueError:
        return 0


def _registry_gpu_entries() -> list[dict[str, Any]]:
    """Read GPU description / VRAM from the display adapter class keys.

    ``Win32_VideoController.AdapterRAM`` is a signed 32-bit value and reports at
    most ~4 GB, so the registry ``qwMemorySize`` value is preferred.
    """
    entries: list[dict[str, Any]] = []
    if not is_windows():
        return entries
    try:
        import winreg  # noqa: PLC0415

        base = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base) as class_key:
            for index in range(32):
                try:
                    sub_name = winreg.EnumKey(class_key, index)
                    with winreg.OpenKey(class_key, sub_name) as sub:
                        desc = str(winreg.QueryValueEx(sub, "DriverDesc")[0])
                        version = str(winreg.QueryValueEx(sub, "DriverVersion")[0])
                        vram = 0
                        try:
                            vram = int(
                                winreg.QueryValueEx(sub, "HardwareInformation.qwMemorySize")[0]
                            )
                        except OSError:
                            vram = 0
                        entries.append({"desc": desc, "driver": version, "vram_bytes": vram})
                except OSError:
                    continue
    except OSError:
        pass
    return entries


def media_type(media_value: Any, bus_value: Any, model: str = "") -> DiskMediaType:
    """Map WMI/Get-PhysicalDisk values to a friendly media type."""
    text = f"{media_value}".lower()
    bus = f"{bus_value}".lower()
    if bus_value == 17 or "nvme" in bus or "nvme" in model.lower():
        return "NVMe"
    if media_value == 4 or "ssd" in text:
        return "SSD"
    if media_value == 3 or "hdd" in text or "hard disk" in text:
        return "HDD"
    if "nvme" in text:
        return "NVMe"
    if "scm" in text:
        return "SSD"
    return "Unknown"


def parse_bios_date(raw: Any) -> str:
    text = str(raw or "")
    if len(text) >= 8 and text[:8].isdigit():
        return f"{text[0:4]}-{text[4:6]}-{text[6:8]}"
    return text


def _volume_label(device: str) -> str:
    return device.rstrip("\\/").rstrip(":")


def _device_from_letter(letter: int | str) -> str:
    if isinstance(letter, int):
        return f"{chr(letter)}:"
    return str(letter)


class SystemInfoCollector:
    """Collects a :class:`SystemSnapshot` with graceful degradation."""

    def __init__(self) -> None:
        self._static: SystemSnapshot | None = None
        self._last_io = self._safe_io_counters()
        self._last_io_time = time.monotonic()
        psutil.cpu_percent(interval=None)  # prime the non-blocking counter

    # -- static ---------------------------------------------------------
    @property
    def static_info(self) -> SystemSnapshot | None:
        return self._static

    def collect_static(self, *, refresh: bool = False) -> SystemSnapshot:
        if self._static is not None and not refresh:
            return self._static

        warnings: list[str] = []
        cpu = self._collect_cpu(warnings)
        memory = self._collect_memory(warnings)
        gpus = self._collect_gpus(warnings)
        os_info = self._collect_os(warnings)
        motherboard = self._collect_motherboard(warnings)
        smart = smart_overview()
        disks = self._collect_disks(smart, warnings)
        snapshot = SystemSnapshot(
            cpu=cpu,
            memory=memory,
            gpus=gpus,
            disks=disks,
            os=os_info,
            motherboard=motherboard,
            collected_at=datetime.now(UTC),
            warnings=warnings,
        )
        self._static = snapshot
        return snapshot

    def collect(self) -> SystemSnapshot:
        snapshot = self.collect_static()
        return self.refresh_live(snapshot)

    def refresh_live(self, snapshot: SystemSnapshot | None = None) -> SystemSnapshot:
        base = snapshot or self._static or self.collect_static()
        memory = psutil.virtual_memory()
        free_by_device: dict[str, int] = {}
        for disk in base.disks:
            try:
                free_by_device[disk.device] = psutil.disk_usage(disk.device + "\\").free
            except OSError:
                continue
        return base.with_live_metrics(
            cpu_usage=self.cpu_usage(),
            memory_used=memory.total - memory.available,
            free_by_device=free_by_device,
            uptime_seconds=self.uptime_seconds(),
        )

    # -- live -----------------------------------------------------------
    @staticmethod
    def cpu_usage() -> float:
        try:
            return float(psutil.cpu_percent(interval=None))
        except Exception:  # pragma: no cover - psutil rarely fails
            return 0.0

    @staticmethod
    def uptime_seconds() -> float:
        try:
            return max(0.0, time.time() - psutil.boot_time())
        except Exception:  # pragma: no cover
            return 0.0

    @staticmethod
    def _safe_io_counters() -> Any:
        try:
            return psutil.disk_io_counters()
        except Exception:  # pragma: no cover
            return None

    def disk_io_rates(self) -> tuple[float, float]:
        """Return read/write bytes per second since the previous call."""
        current = self._safe_io_counters()
        now = time.monotonic()
        elapsed = max(0.001, now - self._last_io_time)
        read_rate = write_rate = 0.0
        if current is not None and self._last_io is not None:
            read_rate = max(0.0, current.read_bytes - self._last_io.read_bytes) / elapsed
            write_rate = max(0.0, current.write_bytes - self._last_io.write_bytes) / elapsed
        self._last_io = current
        self._last_io_time = now
        return read_rate, write_rate

    # -- sections -------------------------------------------------------
    def _collect_cpu(self, warnings: list[str]) -> CPUInfo:
        model = _registry_cpu_name() or platform.processor() or "N/A"
        physical = psutil.cpu_count(logical=False) or 0
        logical = psutil.cpu_count(logical=True) or 0
        base_clock = _registry_cpu_base_mhz()
        boost = 0
        wmi_rows = query_wmi(
            "Win32_Processor",
            [
                "Name",
                "NumberOfCores",
                "NumberOfLogicalProcessors",
                "MaxClockSpeed",
                "CurrentClockSpeed",
            ],
        )
        if wmi_rows:
            row = wmi_rows[0]
            model = str(row.get("Name") or model).strip()
            physical = int(row.get("NumberOfCores") or physical)
            logical = int(row.get("NumberOfLogicalProcessors") or logical)
            max_clock = int(row.get("MaxClockSpeed") or 0)
            current_clock = int(row.get("CurrentClockSpeed") or 0)
            if not base_clock:
                base_clock = current_clock or max_clock
            if max_clock > base_clock:
                boost = max_clock
        else:
            warnings.append("CPU details partially unavailable (WMI)")
        try:
            freq = psutil.cpu_freq()
            if freq and freq.max:
                boost = max(boost, int(freq.max))
            if freq and freq.current and not base_clock:
                base_clock = int(freq.current)
        except Exception:
            pass
        return CPUInfo(
            model=model,
            physical_cores=physical,
            logical_cores=logical,
            base_clock_mhz=base_clock,
            boost_clock_mhz=boost,
            usage_pct=self.cpu_usage(),
        )

    def _collect_memory(self, warnings: list[str]) -> MemoryInfo:
        try:
            memory = psutil.virtual_memory()
            total = int(memory.total)
            used = int(memory.total - memory.available)
        except Exception as exc:  # pragma: no cover
            warnings.append(f"Memory information unavailable: {exc}")
            return MemoryInfo()
        speed = 0
        rows = query_wmi("Win32_PhysicalMemory", ["Speed", "ConfiguredClockSpeed"])
        if rows:
            speed = int(rows[0].get("Speed") or rows[0].get("ConfiguredClockSpeed") or 0)
        return MemoryInfo(
            total_bytes=total,
            used_bytes=used,
            available_bytes=int(memory.available),
            usage_pct=round(100.0 * used / total, 1) if total else 0.0,
            speed_mhz=speed,
        )

    def _collect_gpus(self, warnings: list[str]) -> list[GPUInfo]:
        rows = query_wmi(
            "Win32_VideoController",
            ["Name", "AdapterRAM", "DriverVersion", "AdapterCompatibility"],
        )
        if rows is None:
            rows = as_list(
                powershell_json(
                    "Get-CimInstance Win32_VideoController | "
                    "Select-Object Name,AdapterRAM,DriverVersion,AdapterCompatibility | "
                    "ConvertTo-Json -Compress"
                )
            )
        if not rows:
            warnings.append("GPU information unavailable")
            return []
        registry = _registry_gpu_entries()
        gpus: list[GPUInfo] = []
        for row in rows:
            name = str(row.get("Name") or "N/A").strip()
            vram_mb = 0
            try:
                adapter_ram = int(row.get("AdapterRAM") or 0)
                vram_mb = max(0, adapter_ram // (1024 * 1024))
            except (TypeError, ValueError):
                pass
            driver = str(row.get("DriverVersion") or "")
            for entry in registry:
                desc = str(entry.get("desc", "")).lower()
                if desc and (desc in name.lower() or name.lower() in desc):
                    vram_bytes = int(entry.get("vram_bytes") or 0)
                    if vram_bytes:
                        vram_mb = max(vram_mb, vram_bytes // (1024 * 1024))
                    driver = driver or str(entry.get("driver", ""))
            gpus.append(
                GPUInfo(
                    name=name,
                    vram_mb=vram_mb,
                    driver_version=driver,
                    vendor=str(row.get("AdapterCompatibility") or ""),
                )
            )
        return gpus

    def _collect_os(self, warnings: list[str]) -> OSInfo:
        hostname = socket.gethostname() or platform.node()
        version = ""
        build = ""
        name = "Windows"
        if is_windows():
            key_path = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion"
            product = registry_value("HKEY_LOCAL_MACHINE", key_path, "ProductName")
            display = registry_value("HKEY_LOCAL_MACHINE", key_path, "DisplayVersion")
            current_build = registry_value("HKEY_LOCAL_MACHINE", key_path, "CurrentBuildNumber")
            ubr = registry_value("HKEY_LOCAL_MACHINE", key_path, "UBR")
            if current_build and current_build.isdigit() and int(current_build) >= 22000:
                name = "Windows 11"
            elif product:
                name = product
            version = display or ""
            if current_build:
                build = f"{current_build}.{ubr}" if ubr else current_build
            if not display:
                warnings.append("Windows display version unavailable")
        else:
            name = f"{platform.system()} {platform.release()}"
            version = platform.version()
        return OSInfo(
            name=name,
            version=version,
            build=build,
            architecture=platform.machine(),
            hostname=hostname,
            uptime_seconds=self.uptime_seconds(),
        )

    def _collect_motherboard(self, warnings: list[str]) -> MotherboardInfo:
        boards = query_wmi("Win32_BaseBoard", ["Manufacturer", "Product"])
        bios_rows = query_wmi("Win32_BIOS", ["Manufacturer", "SMBIOSBIOSVersion", "ReleaseDate"])
        if not boards:
            boards = as_list(
                powershell_json(
                    "Get-CimInstance Win32_BaseBoard | Select-Object Manufacturer,Product | "
                    "ConvertTo-Json -Compress"
                )
            )
        if not bios_rows:
            bios_rows = as_list(
                powershell_json(
                    "Get-CimInstance Win32_BIOS | "
                    "Select-Object Manufacturer,SMBIOSBIOSVersion,ReleaseDate | "
                    "ConvertTo-Json -Compress"
                )
            )
        board = boards[0] if boards else {}
        bios = bios_rows[0] if bios_rows else {}
        if not board:
            warnings.append("Motherboard information unavailable")
        return MotherboardInfo(
            manufacturer=str(board.get("Manufacturer") or "").strip(),
            product=str(board.get("Product") or "").strip(),
            bios_vendor=str(bios.get("Manufacturer") or "").strip(),
            bios_version=str(bios.get("SMBIOSBIOSVersion") or "").strip(),
            bios_date=parse_bios_date(bios.get("ReleaseDate")),
        )

    def _physical_disk_map(self) -> dict[str, dict[str, Any]]:
        """Map drive letters to physical disk facts via the Storage WMI namespace."""
        mapping: dict[str, dict[str, Any]] = {}
        partitions = query_wmi(
            "MSFT_Partition",
            ["DiskNumber", "DriveLetter"],
            namespace="root\\Microsoft\\Windows\\Storage",
        )
        physical = query_wmi(
            "MSFT_PhysicalDisk",
            ["DeviceId", "FriendlyName", "MediaType", "BusType", "HealthStatus", "Size"],
            namespace="root\\Microsoft\\Windows\\Storage",
        )
        if not partitions or not physical:
            return mapping
        by_number = {str(row.get("DeviceId")): row for row in physical}
        for part in partitions:
            letter = part.get("DriveLetter")
            if letter in (None, 0):
                continue
            disk = by_number.get(str(part.get("DiskNumber")))
            if disk:
                mapping[_device_from_letter(letter)] = disk
        return mapping

    def _collect_disks(self, smart: SmartStatus, warnings: list[str]) -> list[DiskInfo]:
        physical = self._physical_disk_map()
        disks: list[DiskInfo] = []
        try:
            partitions = psutil.disk_partitions(all=False)
        except Exception as exc:  # pragma: no cover
            warnings.append(f"Disk list unavailable: {exc}")
            return disks

        fallback_models: list[str] = []
        if not physical:
            rows = query_wmi("Win32_DiskDrive", ["Model", "InterfaceType"])
            if rows:
                fallback_models = [str(row.get("Model") or "") for row in rows]
            warnings.append("Disk model/type details partially unavailable")

        for index, part in enumerate(partitions):
            if "cdrom" in part.opts or not part.fstype:
                continue
            try:
                usage = psutil.disk_usage(part.mountpoint)
            except (PermissionError, OSError):
                continue
            device = part.device.rstrip("\\/")
            details = physical.get(device)
            if details is not None:
                model = str(details.get("FriendlyName") or "N/A").strip()
                media = media_type(details.get("MediaType"), details.get("BusType"), model)
                disk_smart: SmartStatus = smart
                health = str(details.get("HealthStatus") or "").lower()
                if "unhealthy" in health or "fail" in health:
                    disk_smart = "failing"
                elif "warning" in health:
                    disk_smart = "warning"
            else:
                model = fallback_models[index] if index < len(fallback_models) else "N/A"
                media = "Unknown"
                disk_smart = smart
            disks.append(
                DiskInfo(
                    device=device,
                    label=_volume_label(device),
                    model=model,
                    media_type=media,
                    total_bytes=int(usage.total),
                    free_bytes=int(usage.free),
                    file_system=part.fstype,
                    smart=disk_smart,
                )
            )
        return disks


def format_uptime(seconds: float) -> str:
    """Human-friendly uptime, e.g. ``2 d 4 h``."""
    minutes = int(seconds // 60)
    days, remainder = divmod(minutes, 60 * 24)
    hours, mins = divmod(remainder, 60)
    if days:
        return f"{days} d {hours} h"
    if hours:
        return f"{hours} h {mins} min"
    return f"{mins} min"


def user_downloads_dir() -> Path:
    profile = os.environ.get("USERPROFILE")
    base = Path(profile) if profile else Path.home()
    return base / "Downloads"


logger.debug("hardware module loaded")
