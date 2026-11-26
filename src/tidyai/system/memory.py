"""Windows memory: live figures and releasing cached or idle pages.

Releasing memory never loses data: Windows writes modified pages to disk first
and reloads anything it needs again.  Without administrator rights only the
working sets of the current user's own programs can be trimmed.
"""

from __future__ import annotations

import ctypes
import mmap
import sys
from collections.abc import Callable, Iterable
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any, Final, Protocol

import psutil
from loguru import logger

_SYSTEM_PAGE_FILES = 18
_SYSTEM_FILE_CACHE = 21
_SYSTEM_MEMORY_LIST = 80
_SYSTEM_COMBINE_MEMORY = 130
_SYSTEM_REGISTRY_RECONCILE = 155
# Commands of the memory list information class.
_EMPTY_WORKING_SETS = 2
_FLUSH_MODIFIED = 3
_PURGE_STANDBY = 4
_PURGE_LOW_PRIORITY_STANDBY = 5

_PROFILE_PRIVILEGE = "SeProfileSingleProcessPrivilege"
_QUOTA_PRIVILEGE = "SeIncreaseQuotaPrivilege"
_TOKEN_ADJUST_AND_QUERY = 0x0028
_PRIVILEGE_ENABLED = 0x0002
_ERROR_NOT_ALL_ASSIGNED = 1300
_PROCESS_SET_QUOTA = 0x0100
_PROCESS_QUERY_LIMITED = 0x1000
_GENERIC_WRITE = 0x40000000
_SHARE_READ_WRITE = 0x0003
_OPEN_EXISTING = 3
_INVALID_HANDLE = ctypes.c_void_p(-1).value


def _share(used: int, total: int) -> float:
    return 100.0 * used / total if total else 0.0


@dataclass(frozen=True)
class MemoryStats:
    """The three figures Mem Reduct shows, in bytes."""

    total: int = 0
    used: int = 0
    #: Space taken inside the page files, and their size.
    page_total: int = 0
    page_used: int = 0
    #: The Windows file cache now, and the largest it has been.
    cache_total: int = 0
    cache_used: int = 0

    @property
    def free(self) -> int:
        return max(0, self.total - self.used)

    @property
    def percent(self) -> float:
        return _share(self.used, self.total)

    @property
    def page_percent(self) -> float:
        return _share(self.page_used, self.page_total)

    @property
    def cache_percent(self) -> float:
        return _share(self.cache_used, self.cache_total)


@dataclass(frozen=True)
class Region:
    id: str
    needs_admin: bool = True
    default: bool = False
    #: May freeze the PC for a moment (Mem Reduct's "freezes" mask).
    freezes: bool = False


#: The order and the defaults follow Mem Reduct.  The two areas it marks as
#: causing freezes (the modified and the whole standby list) are off by default.
REGIONS: Final[tuple[Region, ...]] = (
    Region("working_set", needs_admin=False, default=True),
    Region("system_cache", default=True),
    Region("volume_cache", default=True),
    Region("modified", freezes=True),
    Region("standby", freezes=True),
    Region("standby_low", default=True),
    Region("registry", default=True),
    Region("combine", default=True),
)
REGION_IDS: Final[tuple[str, ...]] = tuple(region.id for region in REGIONS)
DEFAULT_REGIONS: Final[tuple[str, ...]] = tuple(item.id for item in REGIONS if item.default)
RISKY_REGIONS: Final[frozenset[str]] = frozenset(item.id for item in REGIONS if item.freezes)


class _MemoryStatus(ctypes.Structure):
    _fields_ = (
        ("length", wintypes.DWORD),
        ("load", wintypes.DWORD),
        ("total_physical", ctypes.c_ulonglong),
        ("free_physical", ctypes.c_ulonglong),
        ("total_commit", ctypes.c_ulonglong),
        ("free_commit", ctypes.c_ulonglong),
        ("total_virtual", ctypes.c_ulonglong),
        ("free_virtual", ctypes.c_ulonglong),
        ("free_extended", ctypes.c_ulonglong),
    )


class _FileCache(ctypes.Structure):
    """``SYSTEM_FILECACHE_INFORMATION``; sizes in bytes."""

    _fields_ = (
        ("current", ctypes.c_size_t),
        ("peak", ctypes.c_size_t),
        ("faults", wintypes.ULONG),
        ("minimum", ctypes.c_size_t),
        ("maximum", ctypes.c_size_t),
        ("current_with_transition", ctypes.c_size_t),
        ("peak_with_transition", ctypes.c_size_t),
        ("repurposed", wintypes.ULONG),
        ("flags", wintypes.ULONG),
    )


class _PageFile(ctypes.Structure):
    """Start of ``SYSTEM_PAGEFILE_INFORMATION``; sizes in pages."""

    _fields_ = (
        ("next", wintypes.ULONG),
        ("total", wintypes.ULONG),
        ("used", wintypes.ULONG),
        ("peak", wintypes.ULONG),
    )


def _query(information: int, buffer: Any, size: int) -> bool:
    """A read-only system query; it needs no administrator rights."""
    query = ctypes.windll.ntdll.NtQuerySystemInformation
    query.restype = ctypes.c_long
    query.argtypes = (ctypes.c_int, ctypes.c_void_p, wintypes.ULONG, ctypes.c_void_p)
    return bool(query(information, buffer, size, None) >= 0)


def _file_cache() -> tuple[int, int]:
    """``(size now, peak size)`` of the file cache."""
    cache = _FileCache()
    if not _query(_SYSTEM_FILE_CACHE, ctypes.byref(cache), ctypes.sizeof(cache)):
        return 0, 0
    return int(cache.current), max(int(cache.current), int(cache.peak))


def _page_files() -> tuple[int, int]:
    """``(used, size)`` over all page files; zeros when there are none."""
    buffer = ctypes.create_string_buffer(16384)
    if not _query(_SYSTEM_PAGE_FILES, buffer, len(buffer)):
        return 0, 0
    used = total = offset = 0
    while True:
        entry = _PageFile.from_buffer(buffer, offset)
        used += entry.used
        total += entry.total
        if not entry.next:
            break
        offset += entry.next
    return used * mmap.PAGESIZE, total * mmap.PAGESIZE


def read_memory() -> MemoryStats:
    """Current figures; cheap enough to call every second."""
    if sys.platform != "win32":  # pragma: no cover - the product targets Windows
        memory = psutil.virtual_memory()
        return MemoryStats(total=memory.total, used=memory.total - memory.available)
    status = _MemoryStatus()
    status.length = ctypes.sizeof(status)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return MemoryStats()
    page_used, page_total = _page_files()
    cache_used, cache_total = _file_cache()
    return MemoryStats(
        total=status.total_physical,
        used=status.total_physical - status.free_physical,
        page_total=page_total,
        page_used=page_used,
        cache_total=cache_total,
        cache_used=cache_used,
    )


class MemoryApi(Protocol):
    def release(self, region: str, *, elevated: bool) -> str | None:
        """Release one region; ``None`` on success, else the reason."""
        ...


class _LuidAttributes(ctypes.Structure):
    _fields_ = (
        ("low", wintypes.DWORD),
        ("high", wintypes.LONG),
        ("attributes", wintypes.DWORD),
    )


class _Privileges(ctypes.Structure):
    _fields_ = (("count", wintypes.DWORD), ("item", _LuidAttributes))


class _Combine(ctypes.Structure):
    """``MEMORY_COMBINE_INFORMATION_EX``, all zero, as Mem Reduct passes it."""

    _fields_ = (
        ("handle", wintypes.HANDLE),
        ("pages", ctypes.c_size_t),
        ("flags", wintypes.ULONG),
    )


class WindowsMemory:
    """The real implementation, on top of documented and native Windows calls."""

    def __init__(self) -> None:
        self._kernel32: Any = ctypes.WinDLL("kernel32", use_last_error=True)
        self._advapi32: Any = ctypes.WinDLL("advapi32", use_last_error=True)
        self._psapi: Any = ctypes.WinDLL("psapi", use_last_error=True)
        self._ntdll: Any = ctypes.WinDLL("ntdll")
        self._kernel32.OpenProcess.restype = wintypes.HANDLE
        self._kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        self._kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        self._kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        self._kernel32.SetSystemFileCacheSize.argtypes = (
            ctypes.c_size_t,
            ctypes.c_size_t,
            wintypes.DWORD,
        )
        self._psapi.EmptyWorkingSet.argtypes = (wintypes.HANDLE,)
        self._kernel32.FindFirstVolumeW.restype = wintypes.HANDLE
        self._kernel32.FindFirstVolumeW.argtypes = (wintypes.LPWSTR, wintypes.DWORD)
        self._kernel32.FindNextVolumeW.argtypes = (
            wintypes.HANDLE,
            wintypes.LPWSTR,
            wintypes.DWORD,
        )
        self._kernel32.FindVolumeClose.argtypes = (wintypes.HANDLE,)
        self._kernel32.CreateFileW.restype = wintypes.HANDLE
        self._kernel32.CreateFileW.argtypes = (
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HANDLE,
        )
        self._kernel32.FlushFileBuffers.argtypes = (wintypes.HANDLE,)
        self._advapi32.OpenProcessToken.argtypes = (
            wintypes.HANDLE,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.HANDLE),
        )
        self._ntdll.NtSetSystemInformation.restype = ctypes.c_long
        self._ntdll.NtSetSystemInformation.argtypes = (
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.ULONG,
        )

    def _enable(self, privilege: str) -> bool:
        token = wintypes.HANDLE()
        if not self._advapi32.OpenProcessToken(
            self._kernel32.GetCurrentProcess(), _TOKEN_ADJUST_AND_QUERY, ctypes.byref(token)
        ):
            return False
        try:
            wanted = _Privileges(count=1)
            wanted.item.attributes = _PRIVILEGE_ENABLED
            if not self._advapi32.LookupPrivilegeValueW(None, privilege, ctypes.byref(wanted.item)):
                return False
            ctypes.set_last_error(0)
            ok = self._advapi32.AdjustTokenPrivileges(
                token, False, ctypes.byref(wanted), 0, None, None
            )
            return bool(ok) and ctypes.get_last_error() != _ERROR_NOT_ALL_ASSIGNED
        finally:
            self._kernel32.CloseHandle(token)

    def _system(self, information: int, value: Any) -> str | None:
        pointer = None if value is None else ctypes.byref(value)
        size = 0 if value is None else ctypes.sizeof(value)
        status = self._ntdll.NtSetSystemInformation(information, pointer, size)
        return None if status >= 0 else f"status 0x{status & 0xFFFFFFFF:08X}"

    def trim_processes(self, pids: Iterable[int]) -> int:
        """Trim the working sets of the processes this user may adjust."""
        trimmed = 0
        for pid in pids:
            handle = self._kernel32.OpenProcess(
                _PROCESS_SET_QUOTA | _PROCESS_QUERY_LIMITED, False, pid
            )
            if not handle:
                continue
            try:
                if self._psapi.EmptyWorkingSet(handle):
                    trimmed += 1
            finally:
                self._kernel32.CloseHandle(handle)
        return trimmed

    def volumes(self) -> list[str]:
        """``\\\\?\\Volume{...}`` names, without the trailing backslash."""
        name = ctypes.create_unicode_buffer(260)
        search = self._kernel32.FindFirstVolumeW(name, len(name))
        if search in (None, _INVALID_HANDLE):
            return []
        found: list[str] = []
        try:
            while True:
                found.append(name.value.rstrip("\\"))
                if not self._kernel32.FindNextVolumeW(search, name, len(name)):
                    return found
        finally:
            self._kernel32.FindVolumeClose(search)

    def flush_volumes(self) -> str | None:
        """Write every volume's cached file data to disk."""
        flushed = 0
        for volume in self.volumes():
            handle = self._kernel32.CreateFileW(
                volume, _GENERIC_WRITE, _SHARE_READ_WRITE, None, _OPEN_EXISTING, 0, None
            )
            # Empty card readers and the like cannot be opened; that is fine.
            if handle in (None, _INVALID_HANDLE):
                continue
            try:
                if self._kernel32.FlushFileBuffers(handle):
                    flushed += 1
            finally:
                self._kernel32.CloseHandle(handle)
        return None if flushed else "no volume could be flushed"

    def release(self, region: str, *, elevated: bool) -> str | None:
        if region == "working_set" and not elevated:
            return None if self.trim_processes(psutil.pids()) else "no accessible processes"
        if not elevated:
            return "admin_required"
        if region == "volume_cache":
            return self.flush_volumes()
        if region == "system_cache":
            if not self._enable(_QUOTA_PRIVILEGE):
                return "privilege"
            everything = ctypes.c_size_t(-1).value
            if self._kernel32.SetSystemFileCacheSize(everything, everything, 0):
                return None
            return f"error {ctypes.get_last_error()}"
        if not self._enable(_PROFILE_PRIVILEGE):
            return "privilege"
        if region == "combine":
            return self._system(_SYSTEM_COMBINE_MEMORY, _Combine())
        if region == "registry":
            return self._system(_SYSTEM_REGISTRY_RECONCILE, None)
        commands = {
            "working_set": _EMPTY_WORKING_SETS,
            "modified": _FLUSH_MODIFIED,
            "standby": _PURGE_STANDBY,
            "standby_low": _PURGE_LOW_PRIORITY_STANDBY,
        }
        return self._system(_SYSTEM_MEMORY_LIST, ctypes.c_int(commands[region]))


@dataclass(frozen=True)
class MemoryResult:
    before: MemoryStats
    after: MemoryStats
    done: tuple[str, ...] = ()
    failed: tuple[tuple[str, str], ...] = ()
    #: Selected regions left alone because they need administrator rights.
    skipped: tuple[str, ...] = ()

    @property
    def freed(self) -> int:
        return max(0, self.before.used - self.after.used)


def clean_memory(
    regions: Iterable[str],
    *,
    elevated: bool,
    api: MemoryApi | None = None,
    reader: Callable[[], MemoryStats] = read_memory,
) -> MemoryResult:
    """Release the chosen regions that the current rights allow.  Never raises."""
    chosen = set(regions)
    target = api or WindowsMemory()
    before = reader()
    done: list[str] = []
    failed: list[tuple[str, str]] = []
    skipped: list[str] = []
    for region in REGIONS:
        if region.id not in chosen:
            continue
        if region.needs_admin and not elevated:
            skipped.append(region.id)
            continue
        try:
            reason = target.release(region.id, elevated=elevated)
        except OSError as exc:
            reason = str(exc)
        if reason is None:
            done.append(region.id)
        else:
            logger.debug("Memory region {} not released: {}", region.id, reason)
            failed.append((region.id, reason))
    return MemoryResult(before, reader(), tuple(done), tuple(failed), tuple(skipped))
