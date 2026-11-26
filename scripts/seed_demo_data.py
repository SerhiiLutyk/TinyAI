"""Deterministic demo services: fake hardware, files, startup list and history.

Run directly to try the whole application safely on made-up data::

    python scripts/seed_demo_data.py
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import ClassVar

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from tidyai.actions import OptimizerService, StartupController, TweakController  # noqa: E402
from tidyai.actions.uninstall import AppsService  # noqa: E402
from tidyai.cleaner import (  # noqa: E402
    CleanEnvironment,
    CleanerScanner,
    CleanerService,
    build_categories,
)
from tidyai.core.config import ConfigStore, InMemorySecretStore, SafetyConfig  # noqa: E402
from tidyai.core.container import Services  # noqa: E402
from tidyai.core.db import Database  # noqa: E402
from tidyai.safety import RestorePointResult  # noqa: E402
from tidyai.system.apps import RawEntry  # noqa: E402
from tidyai.system.memory import MemoryResult, MemoryStats  # noqa: E402
from tidyai.system.models import (  # noqa: E402
    CPUInfo,
    DiskInfo,
    GPUInfo,
    MemoryInfo,
    MotherboardInfo,
    OSInfo,
    SystemSnapshot,
)
from tidyai.system.power import PowerPlan  # noqa: E402
from tidyai.system.processes import ProcessInfo  # noqa: E402
from tidyai.system.startup import StartupEntry  # noqa: E402

_GB = 1024**3
_MB = 1024**2
_RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"


def demo_snapshot() -> SystemSnapshot:
    return SystemSnapshot(
        cpu=CPUInfo(
            model="AMD Ryzen 7 5800X 8-Core Processor",
            physical_cores=8,
            logical_cores=16,
            base_clock_mhz=3800,
            boost_clock_mhz=4700,
            usage_pct=23.0,
        ),
        memory=MemoryInfo(
            total_bytes=32 * _GB,
            used_bytes=19 * _GB,
            available_bytes=13 * _GB,
            usage_pct=59.0,
            speed_mhz=3600,
        ),
        gpus=[GPUInfo(name="NVIDIA GeForce RTX 3070", vram_mb=8192, driver_version="566.03")],
        disks=[
            DiskInfo(
                device="C:",
                label="C",
                media_type="NVMe",
                total_bytes=930 * _GB,
                free_bytes=212 * _GB,
                smart="ok",
            ),
            DiskInfo(
                device="D:",
                label="D",
                media_type="HDD",
                total_bytes=1860 * _GB,
                free_bytes=240 * _GB,
                smart="ok",
            ),
        ],
        os=OSInfo(name="Windows 11", version="24H2", build="26100", uptime_seconds=15600),
        motherboard=MotherboardInfo(
            manufacturer="ASUS",
            product="ROG STRIX B550-F",
            bios_vendor="AMI",
            bios_version="2803",
        ),
        collected_at=datetime.now(),
    )


class DemoCollector:
    def collect_static(self, *, refresh: bool = False) -> SystemSnapshot:  # noqa: ARG002
        return demo_snapshot()

    def refresh_live(self, snapshot: SystemSnapshot | None = None) -> SystemSnapshot:
        return snapshot or demo_snapshot()

    def disk_io_rates(self) -> tuple[float, float]:
        return (4.0 * _MB, 2.0 * _MB)


def demo_startup(**_: object) -> list[StartupEntry]:
    rows = (
        ("Steam", "Valve", "high", "user"),
        ("Discord", "Discord Inc.", "high", "user"),
        ("Spotify", "Spotify AB", "high", "user"),
        ("OneDrive", "Microsoft", "high", "user"),
        ("Adobe Updater", "Adobe", "high", "user"),
        ("ShareX", "ShareX Team", "low", "user"),
        ("SecurityHealth", "Microsoft", "low", "machine"),
        ("NVIDIA Tray", "NVIDIA", "medium", "machine"),
    )
    return [
        StartupEntry(
            id=f"s_demo{index}",
            name=name,
            command=rf"C:\Program Files\{name}\{name}.exe",
            location=f"{'HKCU' if scope == 'user' else 'HKLM'}\\{_RUN}",
            publisher=publisher,
            impact=impact,  # type: ignore[arg-type]
            scope=scope,  # type: ignore[arg-type]
            hkey="HKCU" if scope == "user" else "HKLM",
            value_name=name,
        )
        for index, (name, publisher, impact, scope) in enumerate(rows)
    ]


def demo_processes(limit: int = 8) -> list[ProcessInfo]:
    rows = (("browser.exe", 2400), ("steam.exe", 640), ("discord.exe", 510), ("code.exe", 480))
    return [ProcessInfo(name=name, ram_mb=ram) for name, ram in rows[:limit]]


def demo_memory() -> MemoryStats:
    return MemoryStats(
        total=32 * _GB,
        used=19 * _GB,
        page_total=16 * _GB,
        page_used=2 * _GB,
        cache_total=4 * _GB,
        cache_used=2 * _GB,
    )


def demo_clean(regions: Sequence[str], *, elevated: bool) -> MemoryResult:
    after = MemoryStats(32 * _GB, 15 * _GB, 16 * _GB, 2 * _GB, 4 * _GB, 1 * _GB)
    return MemoryResult(demo_memory(), after, done=tuple(regions)[:1])


def demo_apps(db: Database) -> AppsService:
    rows = (
        ("Blender", "Blender Foundation", "4.2.0", 1450, "20250914"),
        ("Contoso Photo Studio", "Contoso", "11.3", 2300, "20240302"),
        ("Fabrikam Web Toolbar", "Fabrikam", "2.0", 45, "20230711"),
        ("Microsoft Visual C++ 2022 Redistributable (x64)", "Microsoft", "14.40", 20, "20250110"),
        ("Northwind Games Launcher", "Northwind", "5.8.1", 610, "20260218"),
        ("VLC media player", "VideoLAN", "3.0.21", 180, "20251203"),
        ("Example Chipset Driver", "Example Devices", "10.1", 12, "20240620"),
        ("Tailspin Notes", "Tailspin", "1.4", 95, "20260801"),
    )
    entries = [
        RawEntry(
            False,
            name,
            {
                "DisplayName": name,
                "Publisher": publisher,
                "DisplayVersion": version,
                "EstimatedSize": size * 1024,
                "InstallDate": installed,
                "UninstallString": rf'"C:\Program Files\{publisher}\uninstall.exe"',
            },
        )
        for name, publisher, version, size, installed in rows
    ]
    return AppsService(
        db,
        reader=lambda: entries,
        launcher=lambda _command: 0,
        opener=lambda _uri: None,
        admin_checker=lambda: False,
        exists=lambda _path: True,
    )


class DemoRegistry:
    def __init__(self) -> None:
        self.values = {(_RUN, entry.value_name): (entry.command, 1) for entry in demo_startup()}

    def read(self, key: str, name: str) -> tuple[str, int] | None:
        return self.values.get((key, name))

    def write(self, key: str, name: str, value: str, kind: int) -> None:
        self.values[(key, name)] = (value, kind)

    def delete(self, key: str, name: str) -> None:
        self.values.pop((key, name), None)


class DemoPower:
    guids: ClassVar[dict[str, str]] = {
        "balanced": "381b4222-f694-41f0-9685-ff5bb260df2e",
        "high_performance": "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c",
    }

    def __init__(self) -> None:
        self.active = self.guids["balanced"]

    def list_plans(self) -> list[PowerPlan]:
        return [
            PowerPlan(guid=guid, name=key, key=key, is_active=guid == self.active)
            for key, guid in self.guids.items()
        ]

    def activate(self, guid: str) -> tuple[bool, str]:
        self.active = guid
        return True, "ok"


def _sparse(path: Path, size: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as stream:
        _mark_sparse(stream.fileno())
        stream.truncate(size)


def _mark_sparse(descriptor: int) -> None:
    """Demo files report large sizes without occupying any disk space."""
    if sys.platform != "win32":
        return
    import ctypes  # noqa: PLC0415
    import msvcrt  # noqa: PLC0415
    from ctypes import wintypes  # noqa: PLC0415

    returned = wintypes.DWORD()
    ctypes.windll.kernel32.DeviceIoControl(
        wintypes.HANDLE(msvcrt.get_osfhandle(descriptor)),
        0x900C4,  # FSCTL_SET_SPARSE
        None,
        0,
        None,
        0,
        ctypes.byref(returned),
        None,
    )


def demo_environment(work: Path) -> CleanEnvironment:
    drive = work / "DemoDrive"
    profile = drive / "Users" / "demo"
    env = CleanEnvironment(
        windows=drive / "Windows",
        user_profile=profile,
        local_appdata=profile / "AppData" / "Local",
        roaming_appdata=profile / "AppData" / "Roaming",
        program_data=drive / "ProgramData",
        program_files=(drive / "Program Files",),
    )
    local = env.local_appdata
    files = {
        local / "Temp" / "installer-cache" / "setup.tmp": 820,
        local / "Temp" / "render-preview.tmp": 410,
        env.windows / "Temp" / "update.log": 96,
        local / "Google/Chrome/User Data/Default/Cache/data_3": 640,
        local / "Microsoft/Edge/User Data/Default/Cache/data_2": 188,
        env.roaming_appdata / "discord/Cache/f_000a": 275,
        local / "NVIDIA/DXCache/shader.bin": 530,
        local / "CrashDumps" / "game.exe.4412.dmp": 310,
        local / "Microsoft/Windows/Explorer/thumbcache_256.db": 84,
        env.program_data / "Microsoft/Windows/WER/ReportQueue/report.wer": 22,
    }
    for path, size in files.items():
        _sparse(path, size * _MB)
    _sparse(profile / "Downloads" / "ubuntu-old.iso", 1400 * _MB)
    stamp = datetime(2024, 1, 1).timestamp()
    os.utime(profile / "Downloads" / "ubuntu-old.iso", (stamp, stamp))
    return env


def build_demo_services(work: Path, *, language: str = "uk", theme: str = "dark") -> Services:
    store = ConfigStore(path=work / "config.json", secrets=InMemorySecretStore())
    config = store.load()
    config.ui.language = language  # type: ignore[assignment]
    config.ui.theme = theme  # type: ignore[assignment]
    store.save(config)
    db = Database(work / "demo.sqlite3")
    env = demo_environment(work)
    safety = SafetyConfig(
        large_file_roots=[str(env.user_profile / "Downloads")],
        duplicate_roots=[str(env.user_profile / "Downloads")],
    )
    trash = work / "trash"
    trash.mkdir(exist_ok=True)

    def to_demo_trash(path: str) -> None:
        shutil.move(path, trash / f"{len(list(trash.iterdir()))}-{Path(path).name}")

    def no_restore() -> RestorePointResult:
        return RestorePointResult(created=False, reason="admin_required")

    cleaner = CleanerService(
        db,
        CleanerScanner(env, categories=build_categories(env, safety=safety)),
        trash=to_demo_trash,
        restore_point_factory=no_restore,
    )
    services = Services(
        store=store,
        db=db,
        collector=DemoCollector(),
        startup_loader=demo_startup,
        process_loader=demo_processes,
        memory_reader=demo_memory,
        memory_cleaner=demo_clean,
        autostart_registry=DemoRegistry(),
        apps=demo_apps(db),
        cleaner=cleaner,
    )
    optimizer = OptimizerService(
        db,
        startup_loader=demo_startup,
        process_loader=demo_processes,
        controller=StartupController(work / "Startup", work / "backup", registry=DemoRegistry()),
        power_backend=DemoPower(),
        tweaks=TweakController(DemoRegistry()),
        restore_point_factory=no_restore,
    )
    services.optimizer = optimizer
    _seed_history(services, cleaner, optimizer)
    return services


def _seed_history(services: Services, cleaner: CleanerService, optimizer: OptimizerService) -> None:
    services.capture_baseline()
    result = cleaner.scan()
    cleaner.clean(result, ["wer"])
    state = optimizer.gather("balanced")
    advisor = services.build_advisor()
    plan = optimizer.recommend(state, advisor)
    optimizer.apply(state, plan.items[:1])


def main(argv: Sequence[str] | None = None) -> int:
    work = Path(tempfile.mkdtemp(prefix="tidyai-demo-"))
    os.environ["TIDYAI_DATA_DIR"] = str(work / "appdata")
    os.environ["TIDYAI_OFFLINE"] = "1"

    from tidyai.app import create_application  # noqa: PLC0415
    from tidyai.core.i18n import configure  # noqa: PLC0415
    from tidyai.ui.main_window import MainWindow  # noqa: PLC0415
    from tidyai.ui.theme import apply_theme  # noqa: PLC0415

    app = create_application(list(argv or sys.argv))
    services = build_demo_services(work)
    configure("uk")
    apply_theme(services.config)
    window = MainWindow(services)
    window.show()
    try:
        return app.exec()
    finally:
        # Only the throw-away folder created above is removed.
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
