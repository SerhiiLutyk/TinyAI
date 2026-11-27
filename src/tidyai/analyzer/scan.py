"""Read-only size scan that builds a browsable tree with bounded memory.

Much of the time goes into Windows opening folders, so a few threads walk the
tree at once (the interpreter lock is released during those calls).  More than a
few only compete for that lock.
Every folder keeps all its sub-folders but only its largest files; the rest are
added up as one "other files" figure.  Links and junctions are never followed,
so nothing is counted twice and the walk cannot loop.
"""

from __future__ import annotations

import gc
import heapq
import os
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from operator import itemgetter
from pathlib import Path

from tidyai.analyzer.drive import threads_for

_REPARSE = 0x400
_DIRECTORY = 0x10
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


class _Tally:
    """Counters owned by one thread, merged when the walk is over."""

    def __init__(self) -> None:
        self.files = 0
        self.bytes = 0
        self.denied = 0
        self.current = ""
        self.extensions: dict[str, list[int]] = {}
        self.largest: list[tuple[int, int, DiskNode]] = []


class _Walk:
    """A shared stack of folders still to be listed."""

    def __init__(self, root: DiskNode, location: str, cancel: threading.Event | None) -> None:
        self.cancel = cancel
        self.pending: list[tuple[DiskNode, str]] = [(root, location)]
        self.active = 0
        self.ready = threading.Condition()
        self.finished = threading.Event()
        self.error: BaseException | None = None

    def run(self, tally: _Tally, files_per_folder: int) -> None:
        try:
            while True:
                with self.ready:
                    while not self.pending and self.active and not self.finished.is_set():
                        self.ready.wait()
                    cancelled = self.cancel is not None and self.cancel.is_set()
                    if cancelled or not self.pending or self.finished.is_set():
                        break
                    folder, location = self.pending.pop()
                    self.active += 1
                found = _list_folder(folder, location, tally, files_per_folder)
                with self.ready:
                    self.pending.extend(found)
                    self.active -= 1
                    if found:
                        self.ready.notify(len(found))
                    elif not self.active and not self.pending:
                        break
        except BaseException as exc:  # pragma: no cover - re-raised by the caller
            self.error = exc
        # Whoever leaves first has seen that there is nothing more to do.
        with self.ready:
            self.finished.set()
            self.ready.notify_all()


def _list_folder(
    folder: DiskNode, location: str, tally: _Tally, files_per_folder: int
) -> list[tuple[DiskNode, str]]:
    folders: list[tuple[DiskNode, str]] = []
    files: list[tuple[int, str, float]] = []
    total = 0
    extensions = tally.extensions
    try:
        with os.scandir(location) as entries:
            for entry in entries:
                try:
                    info = entry.stat(follow_symlinks=False)
                    attributes = getattr(info, "st_file_attributes", None)
                    if attributes is None:  # pragma: no cover - not Windows
                        if entry.is_symlink():
                            continue
                        is_dir = entry.is_dir(follow_symlinks=False)
                    elif attributes & _REPARSE:
                        continue
                    else:
                        is_dir = bool(attributes & _DIRECTORY)
                except OSError:
                    tally.denied += 1
                    continue
                name = entry.name
                if is_dir:
                    child = DiskNode(name, True, modified=info.st_mtime, parent=folder)
                    folder.children.append(child)
                    folders.append((child, entry.path))
                    continue
                size = info.st_size
                total += size
                files.append((size, name, info.st_mtime))
                dot = name.rfind(".")
                suffix = name[dot:].lower() if dot > 0 else ""
                bucket = extensions.get(suffix)
                if bucket is None:
                    extensions[suffix] = [size, 1]
                else:
                    bucket[0] += size
                    bucket[1] += 1
    except OSError:
        tally.denied += 1

    folder.size = total
    folder.files = len(files)
    if len(files) > files_per_folder:
        files.sort(key=itemgetter(0), reverse=True)
        rest = files[files_per_folder:]
        folder.other_size = sum(item[0] for item in rest)
        folder.other_files = len(rest)
        del files[files_per_folder:]
    largest = tally.largest
    for size, name, modified in files:
        node = DiskNode(name, False, size=size, files=1, modified=modified, parent=folder)
        folder.children.append(node)
        # ``id`` breaks ties so that nodes themselves are never compared.
        if len(largest) < LARGEST_FILES:
            heapq.heappush(largest, (size, id(node), node))
        elif size > largest[0][0]:
            heapq.heapreplace(largest, (size, id(node), node))
    tally.files += folder.files
    tally.bytes += total
    tally.current = location
    return folders


@contextmanager
def _collector_paused() -> Iterator[None]:
    """Stop Python's cycle collector while the tree is built.

    A scan creates millions of objects that all stay alive, so every collection
    would walk the growing tree again and find nothing.
    """
    was_enabled = gc.isenabled()
    gc.disable()
    try:
        yield
    finally:
        if was_enabled:
            gc.enable()


def scan_tree(
    root: Path,
    *,
    progress: Callable[[AnalyzeProgress], None] | None = None,
    cancel: threading.Event | None = None,
    files_per_folder: int = FILES_PER_FOLDER,
    threads: int | None = None,
) -> DiskScan:
    """Walk ``root`` and aggregate sizes.  Nothing is modified."""
    with _collector_paused():
        return _scan(root, progress, cancel, files_per_folder, threads)


def _scan(
    root: Path,
    progress: Callable[[AnalyzeProgress], None] | None,
    cancel: threading.Event | None,
    files_per_folder: int,
    threads: int | None,
) -> DiskScan:
    started = time.monotonic()
    top = DiskNode(name=str(root), is_dir=True, base=root)
    walk = _Walk(top, str(root), cancel)
    count = threads_for(root) if threads is None else max(1, threads)
    tallies = [_Tally() for _ in range(count)]
    workers = [
        threading.Thread(target=walk.run, args=(tally, files_per_folder), daemon=True)
        for tally in tallies
    ]
    for worker in workers:
        worker.start()
    while not walk.finished.wait(_PROGRESS_EVERY_S):
        if progress is not None:
            progress(
                AnalyzeProgress(
                    sum(tally.files for tally in tallies),
                    sum(tally.bytes for tally in tallies),
                    tallies[0].current,
                )
            )
    for worker in workers:
        worker.join()
    if walk.error is not None:  # pragma: no cover - programming errors only
        raise walk.error

    # Parents come before their children, so reverse order aggregates upwards.
    folders = [top]
    for folder in folders:  # the list grows while it is walked
        folders.extend(child for child in folder.children if child.is_dir)
    for folder in reversed(folders):
        if folder.parent is not None:
            folder.parent.size += folder.size
            folder.parent.files += folder.files
    for folder in folders:
        folder.children.sort(key=lambda node: (-node.size, node.name.lower()))

    extensions: dict[str, list[int]] = {}
    for tally in tallies:
        for suffix, (size, number) in tally.extensions.items():
            bucket = extensions.setdefault(suffix, [0, 0])
            bucket[0] += size
            bucket[1] += number
    ranked = sorted(
        ((name, size, number) for name, (size, number) in extensions.items()),
        key=lambda row: (-row[1], row[0]),
    )
    largest = heapq.nlargest(LARGEST_FILES, (item for tally in tallies for item in tally.largest))
    return DiskScan(
        root=top,
        largest=tuple(node for _, _, node in largest),
        extensions=tuple(ranked[:60]),
        denied=sum(tally.denied for tally in tallies),
        cancelled=cancel is not None and cancel.is_set(),
        seconds=time.monotonic() - started,
    )


def list_small_files(folder: DiskNode, limit: int = 1000) -> list[DiskNode]:
    """Turn a folder's "other files" into items of their own, largest first.

    The scan keeps only the biggest files of a folder; this reads the folder again.
    The folder's totals stay as they are.
    """
    known = {child.name for child in folder.children}
    found: list[tuple[int, str, float]] = []
    try:
        with os.scandir(folder.path) as entries:
            for entry in entries:
                try:
                    info = entry.stat(follow_symlinks=False)
                    attributes = getattr(info, "st_file_attributes", 0)
                    if attributes & (_REPARSE | _DIRECTORY) or entry.is_symlink():
                        continue
                except OSError:
                    continue
                if entry.name not in known:
                    found.append((info.st_size, entry.name, info.st_mtime))
    except OSError:
        return []
    found.sort(key=itemgetter(0), reverse=True)
    added = [
        DiskNode(name, False, size=size, files=1, modified=modified, parent=folder)
        for size, name, modified in found[:limit]
    ]
    folder.children.extend(added)
    folder.children.sort(key=lambda node: (-node.size, node.name.lower()))
    if len(found) <= limit:
        folder.other_size = folder.other_files = 0
    else:
        folder.other_size = max(0, folder.other_size - sum(node.size for node in added))
        folder.other_files = max(0, folder.other_files - len(added))
    return added


def find_by_name(root: DiskNode, text: str, limit: int = 300) -> list[DiskNode]:
    """Folders and listed files whose name contains ``text``, largest first."""
    wanted = text.casefold()
    found: list[DiskNode] = []
    stack = [root]
    while stack:
        # A copy: items may be deleted while another thread is searching.
        for node in list(stack.pop().children):
            if wanted in node.name.casefold():
                found.append(node)
            if node.is_dir:
                stack.append(node)
    return heapq.nlargest(limit, found, key=lambda node: node.size)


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
