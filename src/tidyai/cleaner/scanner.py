"""Read-only filesystem scanner for cleanup categories.

The scanner never mutates anything.  It builds a safety policy from the trusted
category roots, validates every path *before* measuring it, refuses reparse
points and caps the amount of work per category.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path

from loguru import logger

from tidyai.cleaner.categories import (
    CleanCategory,
    CleanEnvironment,
    build_categories,
    expand_glob,
    safe_exists,
)
from tidyai.cleaner.finders import Limits, find_duplicates, find_empty_dirs, find_large_files
from tidyai.cleaner.models import CleanGroup, CleanItem, ScanResult
from tidyai.core.events import ScanProgress
from tidyai.safety import SafetyPolicy

FILE_ATTRIBUTE_REPARSE_POINT = 0x400
ProgressCallback = Callable[[ScanProgress], None]
_MAX_ERRORS_PER_CATEGORY = 20


class CleanerScanner:
    def __init__(
        self,
        environment: CleanEnvironment | None = None,
        *,
        categories: Sequence[CleanCategory] | None = None,
        policy: SafetyPolicy | None = None,
        user_roots: Sequence[Path] | None = None,
        max_items_per_category: int = 5000,
        timeout_per_category_s: float = 20.0,
        max_tree_entries: int = 50_000,
    ) -> None:
        self.environment = environment or CleanEnvironment.defaults()
        self.categories: tuple[CleanCategory, ...] = tuple(
            categories if categories is not None else build_categories(self.environment)
        )
        self.policy = policy or self._build_policy()
        self.rejected_user_roots: tuple[tuple[str, str], ...] = ()
        if user_roots:
            rejected: list[tuple[str, str]] = []
            for root in user_roots:
                decision = self.policy.add_user_root(root)
                if not decision.accepted:
                    rejected.append((str(root), decision.reason))
                    logger.warning("Rejected extra allowlist root {}: {}", root, decision.reason)
            self.rejected_user_roots = tuple(rejected)
        self.max_items_per_category = max(1, max_items_per_category)
        self.timeout_per_category_s = max(1.0, timeout_per_category_s)
        self.max_tree_entries = max(100, max_tree_entries)

    def _build_policy(self) -> SafetyPolicy:
        policy = SafetyPolicy(system=self.environment.system_paths)
        for category in self.categories:
            for root in category.roots:
                if category.finder:
                    policy.add_user_root(root)
                else:
                    policy.add_root(root)
            for pattern in category.files:
                policy.add_root(pattern.parent)
        return policy

    # ------------------------------------------------------------------
    def scan(
        self,
        *,
        progress: ProgressCallback | None = None,
        cancel: threading.Event | None = None,
    ) -> ScanResult:
        cancelled = False
        groups: list[CleanGroup] = []
        total = len(self.categories)
        for index, category in enumerate(self.categories):
            if _is_cancelled(cancel):
                cancelled = True
                break
            self._emit(
                progress,
                ScanProgress(
                    stage="category",
                    category=category.title_key,
                    done=index,
                    total=total,
                ),
            )
            items, errors, skipped, truncated, available = self._scan_category(category, cancel)
            groups.append(
                CleanGroup(
                    category_id=category.id,
                    title_key=category.title_key,
                    description_key=category.description_key,
                    glyph=category.glyph,
                    risk=category.risk,
                    default_on=category.default_on,
                    items=tuple(items),
                    errors=tuple(errors),
                    skipped=skipped,
                    truncated=truncated,
                    available=available,
                )
            )
            self._emit(
                progress,
                ScanProgress(
                    stage="category",
                    category=category.title_key,
                    done=index + 1,
                    total=total,
                ),
            )
        return ScanResult(groups=tuple(groups), cancelled=cancelled)

    # ------------------------------------------------------------------
    def _scan_category(
        self,
        category: CleanCategory,
        cancel: threading.Event | None,
    ) -> tuple[list[CleanItem], list[str], int, bool, bool]:
        deadline = time.monotonic() + self.timeout_per_category_s
        items: list[CleanItem] = []
        errors: list[str] = []
        skipped = 0
        truncated = False
        seen: set[str] = set()

        if category.finder:
            return self._run_finder(category, Limits(deadline, cancel))

        for root in category.roots:
            if _is_cancelled(cancel):
                break
            if time.monotonic() > deadline:
                _add_error(errors, f"timeout: {root}")
                break
            if not safe_exists(root):
                continue
            try:
                verdict = self.policy.check_delete(root)
            except PermissionError:
                _add_error(errors, f"PermissionError: {root}")
                continue
            if not verdict.allowed:
                _add_error(errors, f"{verdict.reason}: {root}")
                continue
            if _is_file(root):
                self._add_path(category, root, items, errors, seen)
                continue
            try:
                with os.scandir(root) as entries:
                    ordered = sorted(entries, key=lambda entry: entry.name.lower())
            except OSError as exc:
                _add_error(errors, f"{type(exc).__name__}: {root}")
                continue
            for entry in ordered:
                if _is_cancelled(cancel):
                    break
                if time.monotonic() > deadline:
                    _add_error(errors, f"timeout: {root}")
                    break
                if len(items) >= self.max_items_per_category:
                    truncated = True
                    _add_error(errors, f"truncated: {root}")
                    break
                entry_path = Path(entry.path)
                failure = self._entry_rejection(entry_path, entry, errors, deadline)
                if failure is not None:
                    skipped += 1
                    continue
                self._add_path(category, entry_path, items, errors, seen)
            if len(items) >= self.max_items_per_category:
                truncated = True
                break

        if not truncated:
            for pattern in category.files:
                for path in expand_glob(pattern):
                    if _is_cancelled(cancel):
                        break
                    if len(items) >= self.max_items_per_category:
                        truncated = True
                        _add_error(errors, f"truncated: {pattern}")
                        break
                    failure = self._file_rejection(path)
                    if failure is not None:
                        skipped += 1
                        continue
                    self._add_path(category, path, items, errors, seen)

        items.sort(key=lambda item: (-item.size_bytes, str(item.path).lower()))
        available = category.has_targets()
        return items, errors, skipped, truncated, available

    def _run_finder(
        self, category: CleanCategory, limits: Limits
    ) -> tuple[list[CleanItem], list[str], int, bool, bool]:
        items: list[CleanItem] = []
        errors: list[str] = []
        seen: set[str] = set()
        skipped = 0
        truncated = False
        for root in category.roots:
            verdict = self.policy.check_delete(root)
            if not verdict.allowed or not root.is_dir():
                _add_error(errors, f"{verdict.reason}: {root}")
                continue
            found: list[tuple[Path, Path | None]]
            if category.finder == "large":
                found = [
                    (path, None)
                    for path in find_large_files(
                        root,
                        limits,
                        min_bytes=category.min_bytes,
                        min_age_days=category.min_age_days,
                    )
                ]
            elif category.finder == "duplicates":
                found = list(find_duplicates(root, limits))
            else:
                found = [(path, None) for path in find_empty_dirs(root, limits)]
            for path, keep in found:
                if len(items) >= self.max_items_per_category:
                    truncated = True
                    _add_error(errors, f"truncated: {root}")
                    break
                if not self.policy.check_delete(path).allowed:
                    skipped += 1
                    continue
                self._add_path(category, path, items, errors, seen, keep_path=keep)
            if limits.expired:
                _add_error(errors, f"timeout: {root}")
                break
        items.sort(key=lambda item: (-item.size_bytes, str(item.path).lower()))
        return items, errors, skipped, truncated, bool(category.roots)

    def _entry_rejection(
        self,
        path: Path,
        entry: os.DirEntry[str],
        errors: list[str],
        deadline: float,
    ) -> str | None:
        verdict = self.policy.check_delete(path)
        if not verdict.allowed:
            _add_error(errors, f"{verdict.reason}: {path}")
            return verdict.reason
        try:
            is_dir = entry.is_dir(follow_symlinks=False)
        except OSError:
            return "stat_failed"
        if is_dir:
            tree = self.policy.check_tree(
                path,
                max_entries=self.max_tree_entries,
                should_stop=lambda: time.monotonic() > deadline,
            )
            if not tree.allowed:
                if tree.truncated:
                    _add_error(errors, f"too_many_entries: {path}")
                return "tree_rejected"
        return None

    def _file_rejection(self, path: Path) -> str | None:
        if not path.is_file():
            return "not_a_file"
        verdict = self.policy.check_delete(path, require_exists=True)
        if not verdict.allowed:
            return verdict.reason
        return None

    def _add_path(
        self,
        category: CleanCategory,
        path: Path,
        items: list[CleanItem],
        errors: list[str],
        seen: set[str],
        *,
        keep_path: Path | None = None,
    ) -> None:
        key = os.path.normcase(str(path))
        if key in seen:
            return
        seen.add(key)
        modified: float | None
        try:
            if path.is_file():
                stat_result = path.stat()
                size, file_count, modified = stat_result.st_size, 1, stat_result.st_mtime
                is_dir = False
            else:
                size, file_count, modified = measure_tree(path, max_entries=self.max_tree_entries)
                is_dir = True
        except OSError as exc:
            _add_error(errors, f"{type(exc).__name__}: {path}")
            return
        if file_count == 0 and size == 0 and category.finder != "empty_dirs":
            return
        items.append(
            CleanItem.create(
                category.id,
                path,
                size_bytes=size,
                file_count=file_count,
                is_dir=is_dir,
                modified_at=modified,
                keep_path=keep_path,
            )
        )

    @staticmethod
    def _emit(progress: ProgressCallback | None, event: ScanProgress) -> None:
        if progress is None:
            return
        try:
            progress(event)
        except Exception:  # pragma: no cover - UI callback must not break a scan
            logger.exception("Scan progress callback failed")


def measure_tree(path: Path, *, max_entries: int = 200_000) -> tuple[int, int, float | None]:
    """Return ``(size, file_count, newest_mtime)`` without following links."""
    if path.is_file():
        try:
            stat_result = path.stat()
        except OSError:
            return 0, 0, None
        return stat_result.st_size, 1, stat_result.st_mtime
    total = 0
    files = 0
    newest: float | None = None
    checked = 0
    stack: list[Path] = [path]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    checked += 1
                    if checked > max_entries:
                        return total, files, newest
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if getattr(info, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT:
                        continue
                    if newest is None or info.st_mtime > newest:
                        newest = info.st_mtime
                    try:
                        is_dir = entry.is_dir(follow_symlinks=False)
                    except OSError:
                        is_dir = False
                    if is_dir:
                        stack.append(Path(entry.path))
                    else:
                        total += info.st_size
                        files += 1
        except OSError:
            continue
    return total, files, newest


def _is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


def _is_cancelled(cancel: threading.Event | None) -> bool:
    return cancel is not None and cancel.is_set()


def _add_error(errors: list[str], text: str) -> None:
    if len(errors) < _MAX_ERRORS_PER_CATEGORY:
        errors.append(text)
