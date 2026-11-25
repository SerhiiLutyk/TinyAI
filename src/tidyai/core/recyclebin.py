"""Make sure "move to Recycle Bin" cannot silently become permanent deletion.

Windows keeps a size limit per drive.  An item larger than the limit, or any
item when the drive is set to "remove immediately", is destroyed instead of
being recycled.  TidyAI refuses such items and tells the user why.
"""

from __future__ import annotations

import ctypes
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

TOO_BIG = "too_big_for_recycle_bin"
BIN_DISABLED = "recycle_bin_disabled"
_SETTINGS_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket\Volume"


@dataclass(frozen=True)
class BinSettings:
    max_bytes: int | None = None
    disabled: bool = False


SettingsReader = Callable[[Path], BinSettings]


def _volume_id(path: Path) -> str:
    """The ``{GUID}`` of the drive that holds ``path``."""
    buffer = ctypes.create_unicode_buffer(64)
    root = f"{path.drive}\\"
    if not ctypes.windll.kernel32.GetVolumeNameForVolumeMountPointW(root, buffer, 64):
        return ""
    value = buffer.value
    start, end = value.find("{"), value.find("}")
    return value[start : end + 1] if 0 <= start < end else ""


def windows_settings(path: Path) -> BinSettings:
    """Read the user's Recycle Bin settings; unknown values mean "no limit"."""
    if sys.platform != "win32":
        return BinSettings()
    import winreg  # noqa: PLC0415

    volume = _volume_id(path)
    if not volume:
        return BinSettings()
    values: dict[str, int] = {}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, f"{_SETTINGS_KEY}\\{volume}") as key:
            for name in ("MaxCapacity", "NukeOnDelete"):
                try:
                    values[name] = int(winreg.QueryValueEx(key, name)[0])
                except (OSError, ValueError):
                    continue
    except OSError:
        return BinSettings()
    capacity = values.get("MaxCapacity")
    return BinSettings(
        max_bytes=None if capacity is None else capacity * 1024 * 1024,
        disabled=values.get("NukeOnDelete") == 1,
    )


def recycle_block_reason(
    path: Path, size_bytes: int, reader: SettingsReader = windows_settings
) -> str | None:
    """Why this item would not survive in the Recycle Bin, or ``None``."""
    try:
        settings = reader(path)
    except OSError:
        return None
    if settings.disabled:
        return BIN_DISABLED
    if settings.max_bytes is not None and size_bytes >= settings.max_bytes:
        return TOO_BIG
    return None
