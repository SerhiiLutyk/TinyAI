"""Read-only size scan that builds a browsable tree with bounded memory.

Every folder keeps all its sub-folders but only its largest files; the rest are
added up as one "other files" figure.  Links and junctions are never followed,
so nothing is counted twice and the walk cannot loop.
"""

from __future__ import annotations

import heapq
import os
import stat
import threading
import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

_REPARSE = 0x400
FILES_PER_FOLDER = 40
LARGEST_FILES = 200
_PROGRESS_EVERY_S = 0.25


@dataclass(eq=False, slots=True)
class DiskNode:
    """One file or folder.  A drive has a million of them, so paths are derived."""

    name: str
    is_dir: bool
    size: int = 0
    files: int = 0
    modified: float = 0.0
    children: list[DiskNode] = field(default_factory=list)
    #: Size and number of small files that are not listed individually.
    other_size: int = 0
    other_files: int = 0
    parent: DiskNode | None = field(default=None, repr=False)
    #: Set only on the root of a scan.
    base: Path | None = None

    @property
    def path(self) -> Path:
        names: list[str] = []
        node = self
        while node.parent is not None:
            names.append(node.name)
            node = node.parent
        top = node.base if node.base is not None else Path(node.name)
        return top.joinpath(*reversed(names))

    @property
    def extension(self) -> str:
        return "" if self.is_dir else self.path.suffix.lower()

    def share(self) -> float:
        """Fraction of the parent folder taken by this node."""
        if self.parent is None or self.parent.size <= 0:
            return 1.0
        return self.size / self.parent.size


@dataclass(frozen=True)
class DiskScan:
    root: DiskNode
    largest: tuple[DiskNode, ...] = ()
    #: ``(extension, bytes, files)`` ordered by size.
    extensions: tuple[tuple[str, int, int], ...] = ()
    denied: int = 0
    cancelled: bool = False
    seconds: float = 0.0


@dataclass(frozen=True)
class AnalyzeProgress:
    files: int
    bytes: int
    current: str


def scan_tree(
    root: Path,
    *,
    progress: Callable[[AnalyzeProgress], None] | None = None,
    cancel: threading.Event | None = None,
    files_per_folder: int = FILES_PER_FOLDER,
) -> DiskScan:
    """Walk ``root`` iteratively and aggregate sizes.  Nothing is modified."""
    started = time.monotonic()
    top = DiskNode(name=str(root), is_dir=True, base=root)
    stack = [(top, str(root))]
    visited: list[DiskNode] = []
    largest: list[tuple[int, int, DiskNode]] = []
    extensions: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    denied = 0
    seen_files = 0
    seen_bytes = 0
    reported = started
    serial = 0
    cancelled = False

    while stack:
        if cancel is not None and cancel.is_set():
            cancelled = True
            break
        folder, location = stack.pop()
        visited.append(folder)
        kept: list[tuple[int, int, DiskNode]] = []
        try:
            with os.scandir(location) as entries:
                for entry in entries:
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        denied += 1
                        continue
                    attributes = getattr(info, "st_file_attributes", 0)
                    if attributes & _REPARSE or stat.S_ISLNK(info.st_mode):
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        child = DiskNode(
                            name=entry.name,
                            is_dir=True,
                            modified=info.st_mtime,
                            parent=folder,
                        )
                        folder.children.append(child)
                        stack.append((child, entry.path))
                        continue
                    size = info.st_size
                    seen_files += 1
                    seen_bytes += size
                    folder.size += size
                    folder.files += 1
                    suffix = os.path.splitext(entry.name)[1].lower()  # noqa: PTH122
                    bucket = extensions[suffix]
                    bucket[0] += size
                    bucket[1] += 1
                    serial += 1
                    # Build node objects only for files that may be listed.
                    if len(kept) < files_per_folder or size > kept[0][0]:
                        node = DiskNode(
                            name=entry.name,
                            is_dir=False,
                            size=size,
                            files=1,
                            modified=info.st_mtime,
                            parent=folder,
                        )
                        if len(kept) < files_per_folder:
                            heapq.heappush(kept, (size, serial, node))
                        else:
                            dropped = heapq.heapreplace(kept, (size, serial, node))
                            folder.other_size += dropped[0]
                            folder.other_files += 1
                        if len(largest) < LARGEST_FILES:
                            heapq.heappush(largest, (size, serial, node))
                        elif size > largest[0][0]:
                            heapq.heapreplace(largest, (size, serial, node))
                    else:
                        folder.other_size += size
                        folder.other_files += 1
        except OSError:
            denied += 1
        folder.children.extend(node for _, _, node in kept)
        if progress is not None and time.monotonic() - reported > _PROGRESS_EVERY_S:
            reported = time.monotonic()
            progress(AnalyzeProgress(seen_files, seen_bytes, location))

    # Parents are visited before children, so reverse order aggregates upwards.
    for folder in reversed(visited):
        if folder.parent is not None:
            folder.parent.size += folder.size
            folder.parent.files += folder.files
    for folder in visited:
        folder.children.sort(key=lambda node: (-node.size, node.name.lower()))

    ranked = sorted(
        ((name, size, count) for name, (size, count) in extensions.items()),
        key=lambda row: -row[1],
    )
    return DiskScan(
        root=top,
        largest=tuple(node for _, _, node in sorted(largest, key=lambda row: -row[0])),
        extensions=tuple(ranked[:60]),
        denied=denied,
        cancelled=cancelled,
        seconds=time.monotonic() - started,
    )


def remove_node(node: DiskNode) -> None:
    """Drop a deleted item from the tree and update every ancestor."""
    parent = node.parent
    if parent is None or node not in parent.children:
        return
    parent.children.remove(node)
    while parent is not None:
        parent.size = max(0, parent.size - node.size)
        parent.files = max(0, parent.files - node.files)
        parent = parent.parent
