"""Live process usage and a polite "please close" for ordinary applications.

TidyAI never terminates a process.  Closing posts the same message as clicking
the window's close button, so the application may ask to save work or refuse.
Only a person can request it: no AI action closes anything.
"""

from __future__ import annotations

import ctypes
import sys
import time
from collections.abc import Callable, Iterable
from ctypes import wintypes
from typing import Final

import psutil

from tidyai.system.processes import ProcessInfo

_WM_CLOSE = 0x0010
_SAMPLE_SECONDS = 0.4
#: Windows itself, security software, drivers' helpers and this application.
PROTECTED: Final[frozenset[str]] = frozenset(
    {
        "system",
        "registry",
        "smss.exe",
        "csrss.exe",
        "wininit.exe",
        "winlogon.exe",
        "services.exe",
        "lsass.exe",
        "svchost.exe",
        "fontdrvhost.exe",
        "dwm.exe",
        "explorer.exe",
        "sihost.exe",
        "ctfmon.exe",
        "taskhostw.exe",
        "runtimebroker.exe",
        "searchhost.exe",
        "startmenuexperiencehost.exe",
        "shellexperiencehost.exe",
        "audiodg.exe",
        "conhost.exe",
        "spoolsv.exe",
        "msmpeng.exe",
        "securityhealthservice.exe",
        "securityhealthsystray.exe",
        "memory compression",
        "system idle process",
        "vmmem",
        "tidyai.exe",
        "python.exe",
        "pythonw.exe",
    }
)


def is_protected(name: str) -> bool:
    return name.strip().lower() in PROTECTED


def sample_processes(limit: int = 25, *, wait_s: float = _SAMPLE_SECONDS) -> list[ProcessInfo]:
    """Memory and processor use grouped by program, measured over a short pause."""
    found = []
    for process in psutil.process_iter():
        try:
            process.cpu_percent(None)  # the first reading only starts the clock
            found.append(process)
        except psutil.Error:
            continue
    time.sleep(max(0.0, wait_s))
    cores = psutil.cpu_count() or 1
    grouped: dict[str, ProcessInfo] = {}
    for process in found:
        try:
            with process.oneshot():
                name = process.name() or "unknown"
                memory = int(process.memory_info().rss / (1024 * 1024))
                cpu = process.cpu_percent(None) / cores
        except psutil.Error:
            continue
        if name.lower() in ("system idle process",):
            continue
        item = grouped.get(name.lower())
        if item is None:
            grouped[name.lower()] = ProcessInfo(name=name, ram_mb=memory, cpu_pct=round(cpu, 1))
        else:
            item.ram_mb += memory
            item.cpu_pct = round(item.cpu_pct + cpu, 1)
            item.instances += 1
    ranked = sorted(grouped.values(), key=lambda item: (-item.ram_mb, -item.cpu_pct))
    return ranked[: max(1, limit)]


def _pids_of(name: str) -> set[int]:
    wanted = name.lower()
    return {
        process.pid
        for process in psutil.process_iter(["name"])
        if str(process.info.get("name") or "").lower() == wanted
    }


def _post_close(pids: Iterable[int]) -> int:
    """Post ``WM_CLOSE`` to the visible top-level windows of these processes."""
    if sys.platform != "win32":
        return 0
    targets = set(pids)
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    asked = 0
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def visit(window: int, _extra: int) -> bool:
        nonlocal asked
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(wintypes.HWND(window), ctypes.byref(owner))
        if (
            owner.value in targets
            and user32.IsWindowVisible(wintypes.HWND(window))
            and user32.PostMessageW(wintypes.HWND(window), _WM_CLOSE, 0, 0)
        ):
            asked += 1
        return True

    user32.EnumWindows(callback_type(visit), 0)
    return asked


def close_application(
    name: str,
    *,
    pids_of: Callable[[str], set[int]] = _pids_of,
    post_close: Callable[[Iterable[int]], int] = _post_close,
) -> int:
    """Ask a program to close its windows.  Returns how many windows were asked."""
    if is_protected(name):
        return 0
    pids = pids_of(name)
    return post_close(pids) if pids else 0
