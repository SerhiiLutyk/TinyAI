"""What in a folder takes the most space, and what the rules call safe to remove.

Both lists come from the finished scan and the local knowledge base.  The
assistant only comments on them afterwards, and can only be stricter.
"""

from __future__ import annotations

import heapq
from dataclasses import dataclass
from itertools import count

from tidyai.analyzer.knowledge import describe
from tidyai.analyzer.scan import DiskNode
from tidyai.safety import RiskLevel

#: Smaller finds are not worth a line.
MIN_SAFE_BYTES = 20 * 1024**2
SAFE_LIMIT = 13
LARGEST_LIMIT = 12
#: A folder that is mostly one child is a wrapper: show the child instead.
_DOMINANT = 0.7
#: Folders that only group other things; their contents say more than they do.
_CONTAINERS = frozenset(
    {
        "users",
        "appdata",
        "local",
        "locallow",
        "roaming",
        "program files",
        "program files (x86)",
        "programdata",
        "downloads",
        "games",
        "steamapps",
        "common",
    }
)


@dataclass(frozen=True)
class Finding:
    node: DiskNode
    risk: RiskLevel
    note: str


def known_safe(
    folder: DiskNode,
    language: str,
    *,
    min_bytes: int = MIN_SAFE_BYTES,
    limit: int = SAFE_LIMIT,
) -> list[Finding]:
    """The largest items the rules call safe; nothing inside them is repeated."""
    found: list[Finding] = []
    stack = [folder]
    while stack:
        for node in stack.pop().children:
            # Smaller folders cannot hold anything big enough.
            if node.size < min_bytes:
                continue
            info = describe(node.path, is_dir=node.is_dir)
            if info.risk is RiskLevel.SAFE:
                found.append(Finding(node, info.risk, info.text(language)))
            elif node.is_dir:
                stack.append(node)
    found.sort(key=lambda item: item.node.size, reverse=True)
    return found[:limit]


def biggest(
    folder: DiskNode,
    language: str,
    *,
    skip: tuple[DiskNode, ...] = (),
    limit: int = LARGEST_LIMIT,
) -> list[Finding]:
    """The largest meaningful items, looking through wrapper folders."""
    skipped = {id(node) for node in skip}
    # A folder around an item listed elsewhere would count it twice.
    around: set[int] = set()
    for node in skip:
        parent = node.parent
        while parent is not None:
            around.add(id(parent))
            parent = parent.parent
    order = count()
    heap = [(-node.size, next(order), node) for node in folder.children]
    heapq.heapify(heap)
    found: list[Finding] = []
    while heap and len(found) < limit:
        _, _, node = heapq.heappop(heap)
        if id(node) in skipped or not node.size:
            continue
        if node.is_dir and node.children:
            largest = max(node.children, key=lambda child: child.size)
            if node.name.lower() in _CONTAINERS or id(node) in around:
                for child in node.children:
                    heapq.heappush(heap, (-child.size, next(order), child))
                continue
            if largest.is_dir and largest.size >= node.size * _DOMINANT:
                heapq.heappush(heap, (-largest.size, next(order), largest))
                continue
        info = describe(node.path, is_dir=node.is_dir)
        found.append(Finding(node, info.risk, info.text(language)))
    return found


def investigate(folder: DiskNode, language: str) -> tuple[list[Finding], list[Finding]]:
    """``(safe to remove, other large items)`` for one scanned folder."""
    safe = known_safe(folder, language)
    return safe, biggest(folder, language, skip=tuple(item.node for item in safe))
