"""Startup entry discovery (user and machine scope).

Sources:

* ``HKCU``/``HKLM`` ``...\\CurrentVersion\\Run`` and ``RunOnce`` (both 32- and
  64-bit registry views),
* the per-user and common Startup folders,
* Task Scheduler logon triggers (best effort, excludes Microsoft tasks).

Only *user-level* entries are ever actionable by the optimizer; machine-level
entries are displayed read-only.  Every entry gets a stable id derived from its
location, which is what the AI response is allowed to reference.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any, Literal

from loguru import logger
from pydantic import BaseModel, ConfigDict, Field

from tidyai.core.utils import is_windows
from tidyai.system.wmi import powershell_json

StartupKind = Literal["registry", "startup_folder", "task"]
StartupScope = Literal["user", "machine"]
Impact = Literal["high", "medium", "low"]

HIGH_IMPACT_TOKENS = (
    "steam",
    "discord",
    "teams",
    "onedrive",
    "spotify",
    "epic",
    "adobe",
    "docker",
    "skype",
    "zoom",
    "launcher",
    "game",
    "obs",
)
MEDIUM_IMPACT_TOKENS = ("update", "updater", "helper", "sync", "tray", "agent", "service")


class StartupEntry(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    name: str
    command: str = ""
    location: str = ""
    kind: StartupKind = "registry"
    scope: StartupScope = "user"
    enabled: bool = True
    impact: Impact = "low"
    publisher: str = "Unknown"
    hkey: str = ""
    value_name: str = ""
    task_path: str = ""
    executable_exists: bool = True


def startup_id(kind: str, location: str, name: str) -> str:
    digest = hashlib.sha1(f"{kind}|{location}|{name}".encode()).hexdigest()
    return f"s_{digest[:10]}"


def estimate_impact(name: str, command: str) -> Impact:
    """Heuristic impact estimate, documented in docs/ARCHITECTURE.md.

    This is a *UI hint*, not a security decision: it never affects what is
    allowed to be changed.
    """
    haystack = f"{name} {command}".lower()
    if any(token in haystack for token in HIGH_IMPACT_TOKENS):
        return "high"
    if any(token in haystack for token in MEDIUM_IMPACT_TOKENS):
        return "medium"
    return "low"


def detect_publisher(command: str, location: str = "") -> str:
    lowered = f"{command} {location}".lower()
    if "\\windows\\system32" in lowered or "\\program files\\microsoft" in lowered:
        return "Microsoft"
    aliases = ("program files (x86)", "program files")
    normalized = f"{command} {location}".replace("/", "\\")
    for alias in aliases:
        marker = f"\\{alias}\\"
        if marker.lower() in normalized.lower():
            tail = normalized[lowered.find(alias.lower()) + len(alias) :]
            parts = [part for part in tail.replace("/", "\\").split("\\") if part]
            if len(parts) >= 2:
                return parts[0]
    if "\\appdata\\local\\" in lowered:
        return "User app"
    return "Unknown"


def _make_entry(
    *,
    name: str,
    command: str,
    location: str,
    kind: StartupKind,
    scope: StartupScope,
    hkey: str = "",
    value_name: str = "",
    task_path: str = "",
    enabled: bool = True,
    check_exists: bool = True,
) -> StartupEntry:
    executable = command.strip().strip('"').split('"')[0].split(" ")[0] if command else ""
    exists = True
    if check_exists and executable.lower().endswith((".exe", ".bat", ".cmd")):
        exists = Path(executable).exists() if "\\" in executable else True
    return StartupEntry(
        id=startup_id(kind, location, name),
        name=name,
        command=command,
        location=location,
        kind=kind,
        scope=scope,
        enabled=enabled,
        impact=estimate_impact(name, command),
        publisher=detect_publisher(command, location),
        hkey=hkey,
        value_name=value_name,
        task_path=task_path,
        executable_exists=exists,
    )


def _read_run_key(
    root: Any,
    root_name: str,
    path: str,
    scope: StartupScope,
    *,
    view_flag: int = 0,
    check_exists: bool = True,
) -> list[StartupEntry]:
    entries: list[StartupEntry] = []
    try:
        import winreg  # noqa: PLC0415

        access = winreg.KEY_READ | view_flag
        with winreg.OpenKey(root, path, 0, access) as key:
            index = 0
            while True:
                try:
                    value_name, value, _ = winreg.EnumValue(key, index)
                except OSError:
                    break
                index += 1
                entries.append(
                    _make_entry(
                        name=str(value_name),
                        command=str(value),
                        location=f"{root_name}\\{path}",
                        kind="registry",
                        scope=scope,
                        hkey=root_name,
                        value_name=str(value_name),
                        check_exists=check_exists,
                    )
                )
    except OSError:
        return entries
    return entries


def read_registry_startup(*, check_exists: bool = True) -> list[StartupEntry]:
    if not is_windows():
        return []
    try:
        import winreg  # noqa: PLC0415
    except ImportError:  # pragma: no cover - non-Windows
        return []
    entries: list[StartupEntry] = []
    run_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
    run_once = r"Software\Microsoft\Windows\CurrentVersion\RunOnce"
    entries += _read_run_key(
        winreg.HKEY_CURRENT_USER, "HKCU", run_path, "user", check_exists=check_exists
    )
    entries += _read_run_key(
        winreg.HKEY_CURRENT_USER, "HKCU", run_once, "user", check_exists=check_exists
    )
    for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
        entries += _read_run_key(
            winreg.HKEY_LOCAL_MACHINE,
            "HKLM",
            run_path,
            "machine",
            view_flag=view,
            check_exists=check_exists,
        )
    return entries


def _startup_folders() -> list[tuple[Path, StartupScope]]:
    folders: list[tuple[Path, StartupScope]] = []
    appdata = os.environ.get("APPDATA")
    programdata = os.environ.get("PROGRAMDATA")
    if appdata:
        folders.append(
            (
                Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup",
                "user",
            )
        )
    if programdata:
        folders.append(
            (
                Path(programdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup",
                "machine",
            )
        )
    return folders


def read_startup_folders() -> list[StartupEntry]:
    entries: list[StartupEntry] = []
    for folder, scope in _startup_folders():
        if not folder.exists():
            continue
        try:
            children = list(folder.iterdir())
        except OSError:
            continue
        for child in children:
            if child.name.lower() == "desktop.ini":
                continue
            entries.append(
                _make_entry(
                    name=child.stem,
                    command=str(child),
                    location=str(folder),
                    kind="startup_folder",
                    scope=scope,
                    check_exists=False,
                )
            )
    return entries


def read_logon_tasks() -> list[StartupEntry]:
    """Best-effort enumeration of non-Microsoft logon tasks."""
    if not is_windows():
        return []
    script = (
        "$ErrorActionPreference='SilentlyContinue';"
        "Get-ScheduledTask | Where-Object {"
        "$_.State -ne 'Disabled' -and $_.TaskPath -notlike '\\Microsoft\\*' -and "
        "($_.Triggers | Where-Object { $_.CimClass.CimClassName -eq 'MSFT_TaskLogonTrigger' })"
        "} | Select-Object TaskName,TaskPath,Author,State | ConvertTo-Json -Compress"
    )
    payload = powershell_json(script, timeout=15.0)
    rows = payload if isinstance(payload, list) else [payload] if isinstance(payload, dict) else []
    entries: list[StartupEntry] = []
    for row in rows:
        name = str(row.get("TaskName") or "").strip()
        path = str(row.get("TaskPath") or "").strip()
        if not name:
            continue
        entry = _make_entry(
            name=name,
            command=f"Task Scheduler: {path}{name}",
            location=f"Task Scheduler\\{path}{name}",
            kind="task",
            scope="user",
            task_path=f"{path}{name}",
            enabled=str(row.get("State") or "").lower() != "disabled",
            check_exists=False,
        )
        entry.publisher = str(row.get("Author") or "Unknown") or "Unknown"
        entries.append(entry)
    return entries


def collect_startup_entries(
    *,
    include_tasks: bool = True,
    check_exists: bool = True,
) -> list[StartupEntry]:
    """Return all startup entries, de-duplicated by id."""
    entries = read_registry_startup(check_exists=check_exists) + read_startup_folders()
    if include_tasks:
        try:
            entries += read_logon_tasks()
        except Exception as exc:  # pragma: no cover - PowerShell variability
            logger.debug("Scheduled task enumeration failed: {}", exc)
    seen: dict[str, StartupEntry] = {}
    for entry in entries:
        seen.setdefault(entry.id, entry)
    return sorted(seen.values(), key=lambda item: (item.scope != "user", item.name.lower()))


def startup_count(entries: list[StartupEntry] | None = None) -> int:
    items = entries if entries is not None else collect_startup_entries()
    return len(items)


class StartupSummary(BaseModel):
    total: int = 0
    user_entries: int = 0
    high_impact: list[StartupEntry] = Field(default_factory=list)
