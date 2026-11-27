"""How hard a drive may be hit: solid-state drives like parallel requests."""

from __future__ import annotations

import ctypes
import os
import sys
from ctypes import wintypes
from pathlib import Path

SOLID_STATE_THREADS = 4
#: A spinning disk gets slower when its head jumps between many folders.
ROTATIONAL_THREADS = 2
UNKNOWN_THREADS = 4

_IOCTL_STORAGE_QUERY_PROPERTY = 0x2D1400
_SEEK_PENALTY_PROPERTY = 7
_OPEN_EXISTING = 3
_SHARE_READ_WRITE = 3


class _Query(ctypes.Structure):
    _fields_ = (
        ("property_id", wintypes.DWORD),
        ("query_type", wintypes.DWORD),
        ("extra", ctypes.c_byte * 1),
    )


class _SeekPenalty(ctypes.Structure):
    _fields_ = (
        ("version", wintypes.DWORD),
        ("size", wintypes.DWORD),
        ("incurs_seek_penalty", ctypes.c_byte),
    )


def seek_penalty(path: Path) -> bool | None:
    """``True`` for a spinning disk, ``False`` for solid state, ``None`` if unknown.

    Asks the volume for one property; needs no administrator rights.
    """
    if sys.platform != "win32" or len(path.drive) != 2:
        return None
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel32.CreateFileW(
        f"\\\\.\\{path.drive}", 0, _SHARE_READ_WRITE, None, _OPEN_EXISTING, 0, None
    )
    if handle == wintypes.HANDLE(-1).value:
        return None
    try:
        query = _Query(_SEEK_PENALTY_PROPERTY, 0)
        answer = _SeekPenalty()
        returned = wintypes.DWORD()
        ok = kernel32.DeviceIoControl(
            wintypes.HANDLE(handle),
            _IOCTL_STORAGE_QUERY_PROPERTY,
            ctypes.byref(query),
            ctypes.sizeof(query),
            ctypes.byref(answer),
            ctypes.sizeof(answer),
            ctypes.byref(returned),
            None,
        )
        return bool(answer.incurs_seek_penalty) if ok else None
    finally:
        kernel32.CloseHandle(handle)


def threads_for(path: Path) -> int:
    penalty = seek_penalty(path)
    if penalty is None:
        wanted = UNKNOWN_THREADS
    else:
        wanted = ROTATIONAL_THREADS if penalty else SOLID_STATE_THREADS
    return max(1, min(wanted, os.cpu_count() or 1))
