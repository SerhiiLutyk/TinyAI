"""Restart TidyAI with administrator rights, only when the user asks.

Windows shows its own consent prompt (UAC); TidyAI cannot grant itself
anything.  Elevation unlocks locations such as ``Windows\\Temp``, the update
cache, restore points and SMART data.  The safety rules stay exactly the same.
"""

from __future__ import annotations

import ctypes
import subprocess
import sys
from collections.abc import Callable, Sequence

from tidyai.safety import is_admin

#: Tells the new instance to wait until the old one has closed.
RESTART_FLAG = "--elevated-restart"
_SW_SHOWNORMAL = 1
# ``ShellExecuteW`` reports success with any value above 32.
_SUCCESS_THRESHOLD = 32

ShellExecute = Callable[[str, str], int]


def relaunch_command(
    argv: Sequence[str] | None = None,
    *,
    frozen: bool | None = None,
    executable: str | None = None,
    stay_hidden: bool = False,
) -> tuple[str, str]:
    """``(program, parameters)`` that start this application again."""
    arguments = list(sys.argv if argv is None else argv)[1:]
    # The user asked for this window, so an autostarted copy must not stay hidden.
    dropped = {RESTART_FLAG} if stay_hidden else {RESTART_FLAG, "--tray", "--mini"}
    arguments = [item for item in arguments if item not in dropped]
    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
    program = executable or sys.executable
    prefix = [] if is_frozen else ["-m", "tidyai"]
    return program, subprocess.list2cmdline([*prefix, *arguments, RESTART_FLAG])


def _shell_execute(program: str, parameters: str) -> int:
    return int(
        ctypes.windll.shell32.ShellExecuteW(
            None, "runas", program, parameters, None, _SW_SHOWNORMAL
        )
    )


def relaunch_as_admin(
    shell_execute: ShellExecute | None = None, *, stay_hidden: bool = False
) -> bool:
    """Ask Windows to start an elevated copy.  ``False`` if refused or failed."""
    if sys.platform != "win32":
        return False
    program, parameters = relaunch_command(stay_hidden=stay_hidden)
    try:
        result = (shell_execute or _shell_execute)(program, parameters)
    except OSError:
        return False
    return result > _SUCCESS_THRESHOLD


def elevate_at_start(
    wanted: bool,
    argv: Sequence[str],
    *,
    stay_hidden: bool = False,
    admin_checker: Callable[[], bool] = is_admin,
    launcher: Callable[..., bool] = relaunch_as_admin,
) -> bool:
    """The optional "always as administrator" setting.  ``True``: exit this copy.

    Windows still asks every time.  Switching between the window and the tray
    carries the restart flag, so a refusal is not asked about again.
    """
    if not wanted or RESTART_FLAG in argv or admin_checker():
        return False
    return launcher(stay_hidden=stay_hidden)
