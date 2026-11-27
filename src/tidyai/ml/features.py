"""Turn a file's path and size into the tokens the model learns from.

Only things that are known both for stored scan results and for a live item are
used, so training and prediction see the same picture.  Rule verdicts and scan
categories are deliberately left out: with them the model would only copy them.
"""

from __future__ import annotations

import re
from pathlib import PureWindowsPath

#: Folders above the item that are described one by one.
_PARENTS = 4
_WORD = re.compile(r"[a-zа-яіїєґ]{3,}")


def extract(path: str, size_bytes: int) -> list[str]:
    """Binary features of one item, for example ``ext=.log`` or ``p1=temp``."""
    item = PureWindowsPath(path)
    parts = [part.casefold() for part in item.parts]
    if item.anchor:
        parts = parts[1:]
    # The account name says nothing about a file and must not be memorised.
    for index in range(len(parts) - 1):
        if parts[index] == "users":
            parts[index + 1] = "<user>"
    name = parts[-1] if parts else ""
    parents = parts[:-1]
    suffix = item.suffix.casefold()
    found = {
        f"ext={suffix[:12] or '<none>'}",
        f"size={max(0, int(size_bytes)).bit_length() // 2}",
        f"depth={min(len(parents), 9)}",
    }
    found.update(f"dir={part}" for part in parents)
    found.update(
        f"p{place}={part}" for place, part in enumerate(reversed(parents[-_PARENTS:]), start=1)
    )
    found.update(f"word={word}" for word in _WORD.findall(name)[:8])
    return sorted(found)
