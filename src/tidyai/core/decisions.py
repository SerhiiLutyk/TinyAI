"""What the user decided about particular files and folders.

"Keep" is a promise: TidyAI refuses to delete that item, anything inside it and
any folder that contains it.  The other two answers are feedback only; they teach
the local model and never loosen a rule.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path


def path_key(path: Path | str) -> str:
    """Comparison form of a path: Windows ignores letter case."""
    return str(Path(path)).rstrip("\\/").casefold()


class KeptPaths:
    """Fast "is this protected?" over a snapshot of the kept paths."""

    def __init__(self, paths: Iterable[Path | str] = ()) -> None:
        self._kept = {path_key(path) for path in paths}
        #: Every folder that has something kept somewhere inside.
        self._holders: set[str] = set()
        for key in self._kept:
            self._holders.update(path_key(parent) for parent in Path(key).parents)

    def __len__(self) -> int:
        return len(self._kept)

    def covers(self, path: Path | str) -> bool:
        """The item itself or a folder above it was kept."""
        if not self._kept:
            return False
        item = Path(path)
        return any(path_key(part) in self._kept for part in (item, *item.parents))

    def protects(self, path: Path | str) -> bool:
        """Deleting ``path`` would remove something the user wants to keep."""
        return self.covers(path) or path_key(path) in self._holders
