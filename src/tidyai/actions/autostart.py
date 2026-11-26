"""Start TidyAI in the notification area when the user signs in.

A single value under the user's ``Run`` key, written only when the user flips
the switch and removed when they flip it back.  It never starts elevated.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from tidyai.actions.startup import ALLOWED_RUN_KEYS, RegistryBackend, WinRegistry

VALUE_NAME = "TidyAI"
TRAY_FLAG = "--tray"
_KEY = ALLOWED_RUN_KEYS[0]
_REG_SZ = 1


def launch_command(*, frozen: bool | None = None, executable: str | None = None) -> str:
    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
    program = executable or sys.executable
    if is_frozen:
        return subprocess.list2cmdline([program, TRAY_FLAG])
    windowless = Path(program).with_name("pythonw.exe")
    runner = str(windowless) if windowless.exists() else program
    return subprocess.list2cmdline([runner, "-m", "tidyai", TRAY_FLAG])


class Autostart:
    def __init__(self, registry: RegistryBackend | None = None) -> None:
        self.registry: RegistryBackend = registry or WinRegistry()

    def enabled(self) -> bool:
        try:
            return self.registry.read(_KEY, VALUE_NAME) is not None
        except OSError:
            return False

    def set(self, on: bool) -> None:
        if on:
            self.registry.write(_KEY, VALUE_NAME, launch_command(), _REG_SZ)
        elif self.enabled():
            self.registry.delete(_KEY, VALUE_NAME)
