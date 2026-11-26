"""Installed desktop programs, read from the registry (never written).

These are the same ``Uninstall`` keys Windows uses for its own list.  Store apps
are not included; Windows settings manage those.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any, Final

UNINSTALL_KEY: Final = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
_VALUES: Final = (
    "DisplayName",
    "DisplayVersion",
    "Publisher",
    "EstimatedSize",
    "InstallDate",
    "InstallLocation",
    "UninstallString",
    "SystemComponent",
    "ParentKeyName",
    "ReleaseType",
    "WindowsInstaller",
)
_UPDATE_TYPES: Final = frozenset({"update", "hotfix", "security update"})
_UPDATE_NAME = re.compile(r"\bKB\d{6,}\b")


@dataclass(frozen=True)
class RawEntry:
    #: ``True`` for entries of the current user (``HKCU``).
    per_user: bool
    key: str
    values: Mapping[str, Any]


@dataclass(frozen=True)
class InstalledApp:
    key: str
    name: str
    publisher: str = ""
    version: str = ""
    #: What the installer declared; 0 when it declared nothing.
    size_bytes: int = 0
    installed: date | None = None
    location: str = ""
    uninstall_command: str = ""
    windows_installer: bool = False
    per_user: bool = False

    @property
    def id(self) -> str:
        return f"{'user' if self.per_user else 'machine'}:{self.key}"


Reader = Callable[[], Iterable[RawEntry]]


def read_registry() -> list[RawEntry]:  # pragma: no cover - thin Windows wrapper
    if sys.platform != "win32":
        return []
    import winreg  # noqa: PLC0415 - exists only on Windows

    sources = (
        (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_64KEY, False),
        (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_32KEY, False),
        (winreg.HKEY_CURRENT_USER, 0, True),
    )
    found: list[RawEntry] = []
    for hive, view, per_user in sources:
        try:
            root = winreg.OpenKey(hive, UNINSTALL_KEY, 0, winreg.KEY_READ | view)
        except OSError:
            continue
        with root:
            for index in range(winreg.QueryInfoKey(root)[0]):
                try:
                    name = winreg.EnumKey(root, index)
                    with winreg.OpenKey(root, name, 0, winreg.KEY_READ | view) as key:
                        values: dict[str, Any] = {}
                        for value in _VALUES:
                            try:
                                values[value] = winreg.QueryValueEx(key, value)[0]
                            except OSError:
                                continue
                except OSError:
                    continue
                found.append(RawEntry(per_user, name, values))
    return found


def _text(values: Mapping[str, Any], name: str) -> str:
    value = values.get(name)
    return value.replace("\x00", "").strip() if isinstance(value, str) else ""


def _number(values: Mapping[str, Any], name: str) -> int:
    value = values.get(name)
    return value if isinstance(value, int) else 0


def _date(text: str) -> date | None:
    if len(text) != 8 or not text.isdigit():
        return None
    try:
        return date(int(text[:4]), int(text[4:6]), int(text[6:]))
    except ValueError:
        return None


def parse_entry(entry: RawEntry) -> InstalledApp | None:
    """``None`` for components, updates and entries without a name."""
    values = entry.values
    name = _text(values, "DisplayName")
    if (
        not name
        or _number(values, "SystemComponent") == 1
        or _text(values, "ParentKeyName")
        or _text(values, "ReleaseType").lower() in _UPDATE_TYPES
        or _UPDATE_NAME.search(name)
    ):
        return None
    return InstalledApp(
        key=entry.key,
        name=name,
        publisher=_text(values, "Publisher"),
        version=_text(values, "DisplayVersion"),
        size_bytes=max(0, _number(values, "EstimatedSize")) * 1024,
        installed=_date(_text(values, "InstallDate")),
        location=_text(values, "InstallLocation").strip('"'),
        uninstall_command=_text(values, "UninstallString"),
        windows_installer=_number(values, "WindowsInstaller") == 1,
        per_user=entry.per_user,
    )


def list_apps(reader: Reader = read_registry) -> list[InstalledApp]:
    """Programs sorted by name; the two registry views are merged."""
    unique: dict[tuple[str, str, bool], InstalledApp] = {}
    for entry in reader():
        app = parse_entry(entry)
        if app is not None:
            unique.setdefault((app.name.lower(), app.version, app.per_user), app)
    return sorted(unique.values(), key=lambda app: app.name.lower())
