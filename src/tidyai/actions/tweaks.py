"""A fixed catalogue of reversible, per-user Windows performance settings.

Only the registry values listed here can ever be written: all of them are under
``HKEY_CURRENT_USER``, none touches security, drivers or services, and every
change stores the previous value (or its absence) so it can be undone.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

from tidyai.actions.startup import RegistryBackend, StartupError
from tidyai.safety import UndoKind, UndoRecord, UndoResult

REG_SZ: Final = 1
REG_DWORD: Final = 4

_CURRENT = r"Software\Microsoft\Windows\CurrentVersion"


@dataclass(frozen=True)
class Setting:
    """One registry value and what it holds when the tweak is on or off."""

    key: str
    name: str
    on: int | str
    off: int | str
    kind: int = REG_DWORD
    #: What Windows does when the value does not exist.
    absent_means_on: bool = False


@dataclass(frozen=True)
class Tweak:
    id: str
    settings: tuple[Setting, ...]
    #: Optimizer modes for which the tweak is recommended.
    modes: tuple[str, ...] = ()
    #: ``True`` when Windows applies it only after signing in again.
    needs_relogin: bool = False

    def text_key(self, part: str) -> str:
        return f"tweak.{self.id}_{part}"


TWEAKS: Final[tuple[Tweak, ...]] = (
    Tweak(
        "game_mode",
        (
            Setting(
                r"Software\Microsoft\GameBar",
                "AutoGameModeEnabled",
                on=1,
                off=0,
                absent_means_on=True,
            ),
        ),
        modes=("performance", "balanced"),
    ),
    Tweak(
        "game_recording_off",
        (
            Setting(r"System\GameConfigStore", "GameDVR_Enabled", on=0, off=1),
            Setting(f"{_CURRENT}\\GameDVR", "AppCaptureEnabled", on=0, off=1),
        ),
        modes=("performance",),
    ),
    Tweak(
        "transparency_off",
        (Setting(f"{_CURRENT}\\Themes\\Personalize", "EnableTransparency", on=0, off=1),),
        modes=("performance",),
    ),
    Tweak(
        "taskbar_animations_off",
        (Setting(f"{_CURRENT}\\Explorer\\Advanced", "TaskbarAnimations", on=0, off=1),),
        modes=("performance",),
        needs_relogin=True,
    ),
    Tweak(
        "window_animations_off",
        (
            Setting(
                r"Control Panel\Desktop\WindowMetrics",
                "MinAnimate",
                on="0",
                off="1",
                kind=REG_SZ,
            ),
        ),
        modes=("performance",),
        needs_relogin=True,
    ),
    Tweak(
        "faster_menus",
        (Setting(r"Control Panel\Desktop", "MenuShowDelay", on="100", off="400", kind=REG_SZ),),
        modes=("performance",),
        needs_relogin=True,
    ),
    Tweak(
        "suggestions_off",
        (
            Setting(
                f"{_CURRENT}\\ContentDeliveryManager",
                "SubscribedContent-338389Enabled",
                on=0,
                off=1,
            ),
            Setting(
                f"{_CURRENT}\\ContentDeliveryManager",
                "SystemPaneSuggestionsEnabled",
                on=0,
                off=1,
            ),
        ),
        modes=("performance", "balanced", "quality"),
    ),
)

TWEAK_IDS: Final[tuple[str, ...]] = tuple(tweak.id for tweak in TWEAKS)
_ALLOWED: Final[Mapping[tuple[str, str], Setting]] = {
    (setting.key, setting.name): setting for tweak in TWEAKS for setting in tweak.settings
}


def find_tweak(tweak_id: str) -> Tweak | None:
    return next((tweak for tweak in TWEAKS if tweak.id == tweak_id), None)


class WinTweakRegistry:
    """``HKEY_CURRENT_USER`` access restricted to the catalogue above."""

    @staticmethod
    def _check(key: str, name: str) -> None:
        if (key, name) not in _ALLOWED:
            raise StartupError("registry value is not allowed")

    def read(self, key: str, name: str) -> tuple[str, int] | None:
        import winreg  # noqa: PLC0415

        self._check(key, name)
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_READ) as handle:
                value, kind = winreg.QueryValueEx(handle, name)
        except FileNotFoundError:
            return None
        return str(value), int(kind)

    def write(self, key: str, name: str, value: str, kind: int) -> None:
        import winreg  # noqa: PLC0415

        self._check(key, name)
        data: int | str = int(value) if kind == REG_DWORD else value
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as handle:
            winreg.SetValueEx(handle, name, 0, kind, data)

    def delete(self, key: str, name: str) -> None:
        import winreg  # noqa: PLC0415

        self._check(key, name)
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as handle:
            winreg.DeleteValue(handle, name)


class TweakController:
    def __init__(self, registry: RegistryBackend | None = None) -> None:
        self.registry: RegistryBackend = registry or WinTweakRegistry()

    def is_on(self, tweak: Tweak) -> bool:
        """``True`` when every value already has the optimised setting."""
        for setting in tweak.settings:
            current = self.registry.read(setting.key, setting.name)
            if current is None:
                if not setting.absent_means_on:
                    return False
            elif current[0] != str(setting.on):
                return False
        return True

    def states(self) -> dict[str, bool]:
        result: dict[str, bool] = {}
        for tweak in TWEAKS:
            try:
                result[tweak.id] = self.is_on(tweak)
            except (OSError, StartupError):
                continue
        return result

    def set(self, tweak: Tweak, enabled: bool) -> UndoRecord:
        """Write the tweak (or the Windows default) and remember what was there."""
        previous: list[dict[str, object]] = []
        for setting in tweak.settings:
            current = self.registry.read(setting.key, setting.name)
            previous.append(
                {
                    "key": setting.key,
                    "name": setting.name,
                    "value": None if current is None else current[0],
                    "type": None if current is None else current[1],
                }
            )
        record = UndoRecord(
            kind=UndoKind.TWEAK,
            target=tweak.id,
            data={"previous": previous},
            description=f"Windows setting changed: {tweak.id}",
        )
        try:
            for setting in tweak.settings:
                value = setting.on if enabled else setting.off
                self.registry.write(setting.key, setting.name, str(value), setting.kind)
        except OSError:
            # Half a change is worse than none: put the old values back.
            self.restore(record)
            raise
        return record

    def restore(self, record: UndoRecord) -> UndoResult:
        try:
            rows = record.data["previous"]
            for row in rows:
                setting = _ALLOWED.get((str(row["key"]), str(row["name"])))
                if setting is None:
                    raise StartupError("registry value is not allowed")
                if row["value"] is None:
                    if self.registry.read(setting.key, setting.name) is not None:
                        self.registry.delete(setting.key, setting.name)
                    continue
                kind = int(row["type"])
                if kind != setting.kind:
                    raise StartupError("unexpected value type")
                value = str(row["value"])
                if kind == REG_DWORD:
                    int(value)
                self.registry.write(setting.key, setting.name, value, kind)
        except (StartupError, OSError, KeyError, TypeError, ValueError) as exc:
            return UndoResult.failure(str(exc))
        return UndoResult.success()
