"""Allowlist roots and path normalisation.

A path is deletable only if it resolves inside one of the explicitly registered
roots.  Roots themselves are validated structurally when added; the policy
additionally rejects roots that the denylist protects (e.g. System32) so a bad
configuration or a compromised category definition cannot widen the blast
radius.
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from tidyai.safety.models import RejectReason


def normalize(path: Path | str) -> Path:
    """Absolute, normalised path without resolving links."""
    return Path(os.path.normpath(os.path.abspath(os.path.expandvars(str(path)))))  # noqa: PTH100


def is_drive_root(path: Path) -> bool:
    return normalize(path).parent == normalize(path)


def has_traversal(path: str) -> bool:
    return any(part == ".." for part in Path(path.replace("/", os.sep)).parts)


def is_unc(path: Path | str) -> bool:
    text = str(path)
    return text.startswith("\\\\") or text.startswith("//")


def is_within(child: Path, root: Path) -> bool:
    """Case-insensitive containment test (NTFS semantics)."""
    child_text = os.path.normcase(os.path.abspath(str(child)))  # noqa: PTH100
    root_text = os.path.normcase(os.path.abspath(str(root)))  # noqa: PTH100
    if child_text == root_text:
        return True
    if not root_text.endswith(os.sep):
        root_text += os.sep
    return child_text.startswith(root_text)


@dataclass(frozen=True)
class RootDecision:
    accepted: bool
    reason: str
    path: Path | None = None


def validate_root(root: Path | str) -> RootDecision:
    """Structural validation shared by :class:`Allowlist` and the policy."""
    text = str(root).strip()
    if not text:
        return RootDecision(False, str(RejectReason.EMPTY_PATH))
    if is_unc(text):
        return RootDecision(False, str(RejectReason.NETWORK_PATH))
    if has_traversal(text):
        return RootDecision(False, str(RejectReason.PATH_TRAVERSAL))
    if not Path(text).is_absolute():
        return RootDecision(False, str(RejectReason.RELATIVE_PATH))
    path = normalize(text)
    if is_drive_root(path):
        return RootDecision(False, str(RejectReason.DRIVE_ROOT))
    return RootDecision(True, "accepted", path)


class Allowlist:
    def __init__(self, roots: Iterable[Path | str] = ()) -> None:
        self._roots: list[Path] = []
        self._rejected: list[tuple[str, str]] = []
        for root in roots:
            self.add(root)

    @property
    def roots(self) -> tuple[Path, ...]:
        return tuple(self._roots)

    @property
    def rejected(self) -> tuple[tuple[str, str], ...]:
        return tuple(self._rejected)

    def add(self, root: Path | str) -> RootDecision:
        decision = validate_root(root)
        if decision.accepted and decision.path is not None:
            if not any(existing == decision.path for existing in self._roots):
                self._roots.append(decision.path)
        else:
            self._rejected.append((str(root), decision.reason))
        return decision

    def remove(self, root: Path | str) -> bool:
        """Remove an exact root; returns ``True`` when it was registered."""
        decision = validate_root(root)
        if not decision.accepted or decision.path is None:
            return False
        target = os.path.normcase(str(decision.path))
        for index, existing in enumerate(self._roots):
            if os.path.normcase(str(existing)) == target:
                del self._roots[index]
                return True
        return False

    def contains(self, path: Path | str) -> bool:
        candidate = normalize(path)
        return any(is_within(candidate, root) for root in self._roots)

    def contains_resolved(self, resolved: Path) -> bool:
        return any(is_within(resolved, root) for root in self._roots)

    def matching_root(self, path: Path | str) -> Path | None:
        candidate = normalize(path)
        matches = [root for root in self._roots if is_within(candidate, root)]
        if not matches:
            return None
        # The most specific root wins for diagnostics.
        return max(matches, key=lambda root: len(str(root)))
