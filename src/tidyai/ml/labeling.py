"""Pick files worth asking the user about, so the model learns from varied places.

Files come from earlier searches and from the user's own folders (the latter is
where most things worth keeping live).  One file per folder is taken in turn, so
a folder with thousands of files cannot crowd out the rest.  Nothing is read but
names and sizes, and nothing leaves the PC.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from itertools import zip_longest
from pathlib import Path

from tidyai.analyzer.knowledge import describe
from tidyai.core.db import Database
from tidyai.core.decisions import path_key

LIMIT = 200
_PERSONAL = ("Documents", "Downloads", "Desktop", "Pictures", "Videos", "Music")
_DEPTH = 2
_PER_FOLDER = 3
_PER_ROOT = 60


@dataclass(frozen=True)
class Candidate:
    path: str
    size_bytes: int
    #: What the rules say; stored with the answer, not shown before it.
    rule: str


def personal_roots() -> tuple[Path, ...]:
    home = Path.home()
    return tuple(home / name for name in _PERSONAL)


def _files(root: Path) -> Iterator[tuple[str, int]]:
    """A few files from each folder near the top of ``root``."""
    stack = [(root, 0)]
    found = 0
    while stack and found < _PER_ROOT:
        folder, depth = stack.pop(0)
        taken = 0
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    if entry.name.startswith((".", "~", "$")) or entry.is_symlink():
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        if depth < _DEPTH:
                            stack.append((Path(entry.path), depth + 1))
                    elif taken < _PER_FOLDER and entry.name.lower() != "desktop.ini":
                        yield entry.path, entry.stat(follow_symlinks=False).st_size
                        taken += 1
                        found += 1
        except OSError:
            continue


def _in_turn(items: Iterable[tuple[str, int]]) -> Iterator[tuple[str, int]]:
    """One item from every folder, then a second from every folder, and so on."""
    folders: dict[str, list[tuple[str, int]]] = {}
    for path, size in items:
        folders.setdefault(path_key(Path(path).parent), []).append((path, size))
    ordered = sorted(folders, key=lambda name: hashlib.sha256(name.encode()).hexdigest())
    for row in zip_longest(*(folders[name] for name in ordered)):
        yield from (item for item in row if item is not None)


def candidates(
    db: Database, *, limit: int = LIMIT, roots: Iterable[Path] | None = None
) -> list[Candidate]:
    """Undecided, existing items; searches and personal folders alternate."""
    seen = {path_key(decision.path) for decision in db.list_decisions()}
    scanned = _in_turn(
        (str(row["path"]), int(row["size_bytes"])) for row in db.training_items(5000)
    )
    own = _in_turn(
        item
        for root in (personal_roots() if roots is None else roots)
        for item in _files(Path(root))
    )
    found: list[Candidate] = []
    for pair in zip_longest(scanned, own):
        for item in pair:
            if item is None or len(found) >= limit:
                continue
            path, size = item
            key = path_key(path)
            if key in seen or not os.path.exists(path):  # noqa: PTH110 - plain strings
                continue
            seen.add(key)
            rule = describe(Path(path), is_dir=os.path.isdir(path)).risk  # noqa: PTH112
            found.append(Candidate(path, size, rule.value))
        if len(found) >= limit:
            break
    return found
