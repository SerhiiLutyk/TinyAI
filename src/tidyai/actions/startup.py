"""Reversible disabling of user-level startup entries.

Three sources are supported, each with a narrow allowlist:

* the two ``HKCU`` Run keys — the value is removed and kept in the undo record;
* shortcuts in the user's Startup folder — moved to a backup folder;
* non-Microsoft logon tasks — disabled with ``schtasks``.

Undo data comes back from the database, so it is validated exactly as strictly
as a fresh request.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Protocol

from tidyai.safety import UndoKind, UndoRecord, UndoResult
from tidyai.system.startup import StartupEntry

ALLOWED_RUN_KEYS: tuple[str, ...] = (
    r"Software\Microsoft\Windows\CurrentVersion\Run",
    r"Software\Microsoft\Windows\CurrentVersion\RunOnce",
)
# Security software, drivers and system components are never touched.
PROTECTED_TOKENS: tuple[str, ...] = (
    "securityhealth",
    "defender",
    "windefend",
    "msascui",
    "antivirus",
    "avast",
    "avgui",
    "kaspersky",
    "eset",
    "bitdefender",
    "malwarebytes",
    "norton",
    "mcafee",
    "sophos",
    "firewall",
    "rtkaud",
    "ctfmon",
    "tidyai",
)
_TASK_PATH = re.compile(r"^\\[^\"<>|*?\r\n]{1,240}$")
_CREATE_NO_WINDOW = 0x08000000

CommandRunner = Callable[[Sequence[str]], tuple[int, str]]


class StartupError(RuntimeError):
    """A startup change was refused or could not be performed."""


class RegistryBackend(Protocol):
    def read(self, key: str, name: str) -> tuple[str, int] | None: ...
    def write(self, key: str, name: str, value: str, kind: int) -> None: ...
    def delete(self, key: str, name: str) -> None: ...


class WinRegistry:
    """``HKEY_CURRENT_USER`` access restricted to :data:`ALLOWED_RUN_KEYS`."""

    @staticmethod
    def _check(key: str) -> None:
        if key not in ALLOWED_RUN_KEYS:
            raise StartupError("registry key is not allowed")

    def read(self, key: str, name: str) -> tuple[str, int] | None:
        import winreg  # noqa: PLC0415

        self._check(key)
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_READ) as handle:
                value, kind = winreg.QueryValueEx(handle, name)
        except FileNotFoundError:
            return None
        return str(value), int(kind)

    def write(self, key: str, name: str, value: str, kind: int) -> None:
        import winreg  # noqa: PLC0415

        self._check(key)
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as handle:
            winreg.SetValueEx(handle, name, 0, kind, value)

    def delete(self, key: str, name: str) -> None:
        import winreg  # noqa: PLC0415

        self._check(key)
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as handle:
            winreg.DeleteValue(handle, name)


def run_command(command: Sequence[str]) -> tuple[int, str]:
    try:
        done = subprocess.run(
            list(command),
            capture_output=True,
            text=True,
            errors="replace",
            timeout=20,
            creationflags=_CREATE_NO_WINDOW,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)
    return done.returncode, (done.stderr or done.stdout or "").strip()[:300]


def is_protected(entry: StartupEntry) -> bool:
    haystack = f"{entry.name} {entry.command}".lower()
    return any(token in haystack for token in PROTECTED_TOKENS)


class StartupController:
    def __init__(
        self,
        startup_dir: Path,
        backup_dir: Path,
        *,
        registry: RegistryBackend | None = None,
        runner: CommandRunner | None = None,
    ) -> None:
        self.startup_dir = startup_dir
        self.backup_dir = backup_dir
        self.registry: RegistryBackend = registry or WinRegistry()
        self._run = runner or run_command

    # -- disable --------------------------------------------------------
    def disable(self, entry: StartupEntry) -> UndoRecord:
        if entry.scope != "user":
            raise StartupError("only user-level entries can be changed")
        if is_protected(entry):
            raise StartupError("security and system entries are protected")
        if entry.kind == "registry":
            return self._disable_registry(entry)
        if entry.kind == "startup_folder":
            return self._disable_shortcut(entry)
        return self._disable_task(entry)

    def _record(self, entry: StartupEntry, data: dict[str, object]) -> UndoRecord:
        return UndoRecord(
            kind=UndoKind.STARTUP_ENTRY,
            target=entry.name,
            data={"source": entry.kind, **data},
            description=f"Startup entry disabled: {entry.name}"[:300],
        )

    def _disable_registry(self, entry: StartupEntry) -> UndoRecord:
        root, _, key = entry.location.partition("\\")
        if root != "HKCU" or key not in ALLOWED_RUN_KEYS:
            raise StartupError("registry key is not allowed")
        current = self.registry.read(key, entry.value_name)
        if current is None:
            raise StartupError("the entry no longer exists")
        record = self._record(
            entry,
            {"key": key, "name": entry.value_name, "value": current[0], "type": current[1]},
        )
        self.registry.delete(key, entry.value_name)
        return record

    def _disable_shortcut(self, entry: StartupEntry) -> UndoRecord:
        source = Path(entry.command)
        if not self._direct_child(source, self.startup_dir) or not source.is_file():
            raise StartupError("shortcut is outside the user Startup folder")
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        target = self.backup_dir / source.name
        counter = 1
        while target.exists():
            target = self.backup_dir / f"{source.stem}.{counter}{source.suffix}"
            counter += 1
        shutil.move(source, target)
        return self._record(entry, {"original": str(source), "backup": str(target)})

    def _disable_task(self, entry: StartupEntry) -> UndoRecord:
        self._check_task(entry.task_path)
        self._task(entry.task_path, "/DISABLE")
        return self._record(entry, {"task": entry.task_path})

    # -- undo -----------------------------------------------------------
    def restore(self, record: UndoRecord) -> UndoResult:
        data = record.data
        try:
            source = data.get("source")
            if source == "registry":
                key, name = str(data["key"]), str(data["name"])
                if key not in ALLOWED_RUN_KEYS:
                    raise StartupError("registry key is not allowed")
                if self.registry.read(key, name) is not None:
                    raise StartupError("an entry with this name already exists")
                self.registry.write(key, name, str(data["value"]), int(data["type"]))
            elif source == "startup_folder":
                original, backup = Path(str(data["original"])), Path(str(data["backup"]))
                if not self._direct_child(original, self.startup_dir) or not self._direct_child(
                    backup, self.backup_dir
                ):
                    raise StartupError("undo paths are not allowed")
                if original.exists() or not backup.is_file():
                    raise StartupError("the shortcut cannot be restored")
                shutil.move(backup, original)
            elif source == "task":
                task = str(data["task"])
                self._check_task(task)
                self._task(task, "/ENABLE")
            else:
                raise StartupError("unknown startup source")
        except (StartupError, OSError, KeyError, ValueError) as exc:
            return UndoResult.failure(str(exc))
        return UndoResult.success()

    # -- helpers --------------------------------------------------------
    @staticmethod
    def _direct_child(path: Path, parent: Path) -> bool:
        if ".." in path.parts or not path.is_absolute():
            return False
        return path.parent.resolve() == parent.resolve()

    @staticmethod
    def _check_task(task: str) -> None:
        if not _TASK_PATH.match(task) or task.lower().startswith("\\microsoft\\"):
            raise StartupError("scheduled task is not allowed")

    def _task(self, task: str, switch: str) -> None:
        code, output = self._run(["schtasks", "/Change", "/TN", task, switch])
        if code != 0:
            raise StartupError(output or "schtasks failed")
