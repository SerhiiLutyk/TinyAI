"""Chooses what to start: the full window or the small tray-only mode.

Nothing heavy is imported here, so the tray mode stays small in memory.
"""

from __future__ import annotations

import sys

#: Tray only, started when the window is sent to the tray.
MINI_FLAG = "--mini"
#: Tray only, started together with Windows.
TRAY_FLAG = "--tray"


def wants_tray(argv: list[str]) -> bool:
    return MINI_FLAG in argv or TRAY_FLAG in argv


def main(argv: list[str] | None = None) -> int:
    if wants_tray(sys.argv if argv is None else argv):
        from tidyai.mini import main as run  # noqa: PLC0415 - keeps the other mode unloaded
    else:
        from tidyai.app import main as run  # noqa: PLC0415
    return run(argv)
