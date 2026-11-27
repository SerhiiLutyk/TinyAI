"""Varied training examples from this PC, labelled by the rules.

Searches only ever record a handful of places, mostly caches, so a model trained
on them alone is lost anywhere else.  Here a few files are taken from many
folders and marked with what the local knowledge base says about them.  Only
names and sizes are read; the result stays on this PC.
"""

from __future__ import annotations

import os
import random
import time
from collections.abc import Iterable
from pathlib import Path

from tidyai.analyzer.knowledge import describe
from tidyai.ml.dataset import Example

_REPARSE = 0x400
_PER_FOLDER = 3
_DEPTH = 6
#: Training must not wait for a slow disk for ever.
_SECONDS = 60.0


def this_pc() -> tuple[tuple[Path, int], ...]:
    """``(folder, how many files at most)`` for the places worth learning from."""
    home = Path.home()
    system = Path(os.environ.get("SYSTEMDRIVE", "C:") + os.sep)
    return (
        (home / "AppData" / "Local", 1500),
        (home / "AppData" / "Roaming", 700),
        (home / "Downloads", 500),
        (home / "Documents", 500),
        (home / "Desktop", 300),
        (home / "Pictures", 200),
        (system / "Windows", 700),
        (system / "Program Files", 700),
        (system / "ProgramData", 300),
    )


def harvest(roots: Iterable[tuple[Path, int]] | None = None) -> list[Example]:
    """A few files from many folders; links are not followed."""
    deadline = time.monotonic() + _SECONDS
    found: list[Example] = []
    for root, limit in this_pc() if roots is None else roots:
        found.extend(_walk(Path(root), limit, deadline))
    return found


def _walk(root: Path, limit: int, deadline: float) -> list[Example]:
    found: list[Example] = []
    waiting = [(root, 0)]
    # A fixed seed: the same disk gives the same examples.
    order = random.Random(1)
    while waiting and len(found) < limit and time.monotonic() < deadline:
        folder, depth = waiting.pop(order.randrange(len(waiting)))
        taken = 0
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    info = entry.stat(follow_symlinks=False)
                    if entry.is_symlink() or getattr(info, "st_file_attributes", 0) & _REPARSE:
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        if depth < _DEPTH:
                            waiting.append((Path(entry.path), depth + 1))
                    elif taken < _PER_FOLDER and len(found) < limit:
                        risk = describe(Path(entry.path), is_dir=False).risk
                        found.append(Example(entry.path, info.st_size, risk, "disk", risk))
                        taken += 1
        except OSError:
            continue
    return found
