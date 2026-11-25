"""Cleaner domain models: categories, found items and scan/clean reports.

The models are plain dataclasses so they can cross the worker/UI boundary and be
serialised into the ``scan_items`` table without depending on Qt.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

from tidyai.safety import RestorePointResult, RiskLevel


def make_item_id(category_id: str, path: Path) -> str:
    digest = hashlib.sha256(f"{category_id}|{path}".encode()).hexdigest()
    return digest[:20]


@dataclass(frozen=True)
class CleanItem:
    """One top-level entry (file or directory) that may be removed."""

    id: str
    category_id: str
    path: Path
    size_bytes: int
    file_count: int
    is_dir: bool
    modified_at: float | None = None
    # For duplicates: the identical file that stays on disk.
    keep_path: Path | None = None

    @classmethod
    def create(
        cls,
        category_id: str,
        path: Path,
        *,
        size_bytes: int,
        file_count: int,
        is_dir: bool,
        modified_at: float | None = None,
        keep_path: Path | None = None,
    ) -> CleanItem:
        return cls(
            id=make_item_id(category_id, path),
            category_id=category_id,
            path=path,
            size_bytes=max(0, int(size_bytes)),
            file_count=max(0, int(file_count)),
            is_dir=is_dir,
            modified_at=modified_at,
            keep_path=keep_path,
        )

    def as_scan_row(self, risk: str = "safe") -> dict[str, object]:
        return {
            "id": self.id,
            "category": self.category_id,
            "path": str(self.path),
            "size_bytes": self.size_bytes,
            "file_count": self.file_count,
            "risk": risk,
            "ai_verdict": None,
            "reason": "",
            "selected": False,
        }


@dataclass(frozen=True)
class CleanGroup:
    """All candidates found for one category."""

    category_id: str
    title_key: str
    description_key: str
    glyph: str
    risk: RiskLevel
    default_on: bool
    items: tuple[CleanItem, ...] = ()
    errors: tuple[str, ...] = ()
    skipped: int = 0
    truncated: bool = False
    available: bool = True

    @property
    def total_bytes(self) -> int:
        return sum(item.size_bytes for item in self.items)

    @property
    def file_count(self) -> int:
        return sum(item.file_count for item in self.items)

    @property
    def item_count(self) -> int:
        return len(self.items)

    @property
    def has_items(self) -> bool:
        return bool(self.items)


@dataclass(frozen=True)
class ScanResult:
    groups: tuple[CleanGroup, ...]
    scan_id: int = 0
    cancelled: bool = False
    errors: tuple[str, ...] = ()

    @property
    def total_bytes(self) -> int:
        return sum(group.total_bytes for group in self.groups)

    @property
    def file_count(self) -> int:
        return sum(group.file_count for group in self.groups)

    @property
    def item_count(self) -> int:
        return sum(group.item_count for group in self.groups)

    @property
    def category_count(self) -> int:
        return sum(1 for group in self.groups if group.has_items)

    def group(self, category_id: str) -> CleanGroup | None:
        for group in self.groups:
            if group.category_id == category_id:
                return group
        return None

    def items_for(self, category_ids: set[str] | frozenset[str]) -> tuple[CleanItem, ...]:
        return tuple(
            item
            for group in self.groups
            if group.category_id in category_ids
            for item in group.items
        )

    def without_items(self, removed_ids: set[str]) -> ScanResult:
        groups = tuple(
            CleanGroup(
                category_id=group.category_id,
                title_key=group.title_key,
                description_key=group.description_key,
                glyph=group.glyph,
                risk=group.risk,
                default_on=group.default_on,
                items=tuple(item for item in group.items if item.id not in removed_ids),
                errors=group.errors,
                skipped=group.skipped,
                truncated=group.truncated,
                available=group.available,
            )
            for group in self.groups
        )
        return ScanResult(
            groups=groups,
            scan_id=self.scan_id,
            cancelled=self.cancelled,
            errors=self.errors,
        )


@dataclass(frozen=True)
class CleanReport:
    dry_run: bool
    freed_bytes: int
    deleted: int
    skipped: int
    errors: tuple[str, ...] = ()
    removed_ids: tuple[str, ...] = ()
    restore_point: RestorePointResult | None = None
    cancelled: bool = False
