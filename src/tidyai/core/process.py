"""Start another copy of TidyAI, to switch between the window and the tray mode."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable, Sequence
from typing import Any

from tidyai.core.elevation import RESTART_FLAG


def spawn_self(
    flags: Sequence[str],
    *,
    popen: Callable[..., Any] = subprocess.Popen,
    frozen: bool | None = None,
    executable: str | None = None,
) -> bool:
    """The new copy waits until this one has closed.  ``False`` if it cannot start."""
    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
    program = executable or sys.executable
    prefix = [] if is_frozen else ["-m", "tidyai"]
    # A one-file build must unpack itself again: this copy removes its files on exit.
    environment = {**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}
    try:
        popen([program, *prefix, *flags, RESTART_FLAG], env=environment, close_fds=True)
    except OSError:
        return False
    return True
