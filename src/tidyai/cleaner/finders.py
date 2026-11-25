"""Finders for large old files, duplicates and empty folders.

They only look inside folders the user selected, never follow reparse points,
respect a deadline and never read anything but what is needed for hashing.
Their results are *suggestions*: every one is validated by the safety policy and
none is ever pre-selected.
"""

from __future__ import annotations

import hashlib
import os
import stat
import threading
import time
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

_REPARSE = 0x400
_SKIP_DIRS = frozenset({".git", ".svn", ".hg", "node_modules", ".venv", "$recycle.bin"})
_PARTIAL = 64 * 1024
_MIN_DUPLICATE = 64 * 1024


@dataclass(frozen=True)
class Limits:
    deadline: float
    cancel: threading.Event | None = None

    @property
    def expired(self) -> bool:
        if self.cancel is not None and self.cancel.is_set():
            return True
        return time.monotonic() > self.deadline


def _walk(root: Path, limits: Limits) -> Iterator[tuple[Path, list[os.DirEntry[str]]]]:
    """Yield ``(directory, entries)`` breadth-first without following links."""
    stack = [root]
    while stack and not limits.expired:
        current = stack.pop(0)
        try:
            with os.scandir(current) as handle:
                entries = list(handle)
        except OSError:
            continue
        yield current, entries
        for entry in entries:
            if entry.name.lower() in _SKIP_DIRS:
                continue
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISDIR(info.st_mode) and not (
                getattr(info, "st_file_attributes", 0) & _REPARSE
            ):
                stack.append(Path(entry.path))


def _files(root: Path, limits: Limits) -> Iterator[tuple[Path, os.stat_result]]:
    for _directory, entries in _walk(root, limits):
        for entry in entries:
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISREG(info.st_mode) and not (
                getattr(info, "st_file_attributes", 0) & _REPARSE
            ):
                yield Path(entry.path), info


def find_large_files(
    root: Path,
    limits: Limits,
    *,
    min_bytes: int,
    min_age_days: int,
    now: float | None = None,
) -> list[Path]:
    """Files above the size threshold not accessed or modified recently."""
    cutoff = (time.time() if now is None else now) - min_age_days * 86400
    return [
        path
        for path, info in _files(root, limits)
        if info.st_size >= min_bytes and max(info.st_atime, info.st_mtime) <= cutoff
    ]


def file_digest(path: Path, *, limit: int | None = None) -> str | None:
    digest = hashlib.blake2b(digest_size=32)
    try:
        with path.open("rb") as stream:
            if limit is not None:
                digest.update(stream.read(limit))
            else:
                while chunk := stream.read(1024 * 1024):
                    digest.update(chunk)
    except OSError:
        return None
    return digest.hexdigest()


def find_duplicates(
    root: Path, limits: Limits, *, min_bytes: int = _MIN_DUPLICATE
) -> list[tuple[Path, Path]]:
    """``(copy, original)`` pairs: size, then partial hash, then full hash.

    The oldest file of each identical set is the original and is never offered.
    """
    by_size: dict[int, list[tuple[float, Path]]] = defaultdict(list)
    for path, info in _files(root, limits):
        if info.st_size >= min_bytes:
            by_size[info.st_size].append((info.st_mtime, path))
    pairs: list[tuple[Path, Path]] = []
    for group in by_size.values():
        if len(group) < 2 or limits.expired:
            continue
        partial: dict[str, list[tuple[float, Path]]] = defaultdict(list)
        for mtime, path in group:
            if (head := file_digest(path, limit=_PARTIAL)) is not None:
                partial[head].append((mtime, path))
        for similar in partial.values():
            if len(similar) < 2:
                continue
            full: dict[str, list[tuple[float, str, Path]]] = defaultdict(list)
            for mtime, path in similar:
                if limits.expired:
                    break
                if (value := file_digest(path)) is not None:
                    full[value].append((mtime, str(path), path))
            for identical in full.values():
                if len(identical) < 2:
                    continue
                ordered = sorted(identical, key=lambda row: (row[0], len(row[1]), row[1]))
                original = ordered[0][2]
                pairs.extend((copy, original) for _, _, copy in ordered[1:])
    return pairs


def find_empty_dirs(root: Path, limits: Limits) -> list[Path]:
    """Topmost directories below ``root`` that contain no files at all."""
    children: dict[Path, list[Path]] = {}
    occupied: set[Path] = set()
    for directory, entries in _walk(root, limits):
        children[directory] = []
        for entry in entries:
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError:
                occupied.add(directory)
                continue
            plain_dir = stat.S_ISDIR(info.st_mode) and not (
                getattr(info, "st_file_attributes", 0) & _REPARSE
            )
            if plain_dir and entry.name.lower() not in _SKIP_DIRS:
                children[directory].append(Path(entry.path))
            else:
                occupied.add(directory)
    if limits.expired:
        return []  # a partial walk cannot prove that anything is empty
    empty: set[Path] = set()
    for directory in reversed(list(children)):
        if directory not in occupied and all(child in empty for child in children[directory]):
            empty.add(directory)
    return sorted(
        (
            path
            for path in empty
            if path != root and (path.parent == root or path.parent not in empty)
        ),
        key=str,
    )
