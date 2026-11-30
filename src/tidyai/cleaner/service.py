"""Cleanup orchestration: scan persistence, re-validation, trash and audit.

The service is the only place that mutates the filesystem.  It never trusts the
scan result: every selected item is validated again, immediately before the
operation, and every attempt is audited.
"""

from __future__ import annotations

import shutil
import threading
from collections.abc import Callable, Iterable
from dataclasses import replace
from pathlib import Path

from loguru import logger
from send2trash import send2trash

from tidyai.cleaner.finders import file_digest
from tidyai.cleaner.models import CleanItem, CleanReport, ScanResult
from tidyai.cleaner.scanner import CleanerScanner, measure_tree
from tidyai.core.db import Database
from tidyai.core.events import CleanProgress, ScanProgress
from tidyai.safety import RestorePointResult, create_restore_point

CleanProgressCallback = Callable[[CleanProgress], None]
TrashFunction = Callable[[str], None]
RestorePointFactory = Callable[[], RestorePointResult]


def _default_restore_point() -> RestorePointResult:
    return create_restore_point("TidyAI before cleanup")


class CleanerService:
    def __init__(
        self,
        db: Database,
        scanner: CleanerScanner | None = None,
        *,
        trash: TrashFunction | None = None,
        allow_permanent: bool = False,
        require_restore_point: bool = True,
        restore_point_factory: RestorePointFactory | None = None,
        recycle_guard: Callable[[Path, int], str | None] | None = None,
    ) -> None:
        self.db = db
        self.scanner = scanner or CleanerScanner()
        self._trash: TrashFunction = trash or send2trash
        self.allow_permanent = allow_permanent
        self.require_restore_point = require_restore_point
        self._restore_point_factory = restore_point_factory or _default_restore_point
        self._restore_result: RestorePointResult | None = None
        # Refuses items that Windows would delete permanently instead.
        self._recycle_guard = recycle_guard

    # ------------------------------------------------------------------
    def scan(
        self,
        *,
        progress: Callable[[ScanProgress], None] | None = None,
        cancel: threading.Event | None = None,
    ) -> ScanResult:
        scan_id = self.db.start_scan("clean")
        try:
            result = self.scanner.scan(progress=progress, cancel=cancel)
        except Exception as exc:
            self.db.finish_scan(
                scan_id,
                status="failed",
                total_size_bytes=0,
                item_count=0,
                summary={"error": str(exc)[:300]},
            )
            raise
        rows: list[dict[str, object]] = []
        for group in result.groups:
            for item in group.items:
                rows.append(item.as_scan_row(group.risk.value))
        if rows:
            self.db.add_scan_items(scan_id, rows)
        self.db.finish_scan(
            scan_id,
            status="cancelled" if result.cancelled else "complete",
            total_size_bytes=result.total_bytes,
            item_count=result.file_count,
            summary={
                "categories": {
                    group.category_id: {
                        "bytes": group.total_bytes,
                        "items": group.item_count,
                        "files": group.file_count,
                        "risk": group.risk.value,
                        "skipped": group.skipped,
                    }
                    for group in result.groups
                    if group.item_count
                },
                "errors": list(result.errors)[:20],
                "cancelled": result.cancelled,
            },
        )
        return replace(result, scan_id=scan_id)

    # ------------------------------------------------------------------
    def clean(
        self,
        scan: ScanResult,
        category_ids: Iterable[str],
        *,
        dry_run: bool = False,
        permanent: bool = False,
        progress: CleanProgressCallback | None = None,
        cancel: threading.Event | None = None,
        item_ids: Iterable[str] | None = None,
    ) -> CleanReport:
        if permanent and not self.allow_permanent:
            raise ValueError("permanent deletion is disabled by configuration")
        wanted = set(category_ids)
        items = list(scan.items_for(wanted))
        if item_ids is not None:
            chosen = set(item_ids)
            items = [item for item in items if item.id in chosen]
        total = len(items)
        if not items:
            return CleanReport(dry_run=dry_run, freed_bytes=0, deleted=0, skipped=0)

        restore_result: RestorePointResult | None = None
        if not dry_run and self.require_restore_point:
            restore_result = self._restore_point_once()

        kept = self.db.kept_paths()
        freed = 0
        deleted = 0
        skipped = 0
        errors: list[str] = []
        removed: list[str] = []
        cancelled = False
        for index, item in enumerate(items):
            if cancel is not None and cancel.is_set():
                cancelled = True
                break
            self._emit(progress, index, total, str(item.path), freed)
            reason = "user_keep" if kept.protects(item.path) else self._revalidate(item)
            if reason is None and not permanent and self._recycle_guard is not None:
                reason = self._recycle_guard(item.path, item.size_bytes)
            if reason is not None:
                skipped += 1
                self._audit("clean", "blocked", item.path, "blocked", reason)
                _add_error(errors, f"{reason}: {item.path}")
                continue
            if dry_run:
                freed += item.size_bytes
                deleted += 1
                self._audit("dry_run", "cleanup", item.path, "planned", f"{item.size_bytes} bytes")
                continue
            try:
                self._delete(item, permanent=permanent)
            except Exception as exc:
                skipped += 1
                _add_error(errors, f"{type(exc).__name__}: {item.path}")
                self._audit("clean", "cleanup", item.path, "failed", str(exc)[:300])
                logger.warning("Cleanup failed for {}: {}", item.path, exc)
                continue
            freed += item.size_bytes
            deleted += 1
            removed.append(item.id)
            self._record_success(item, permanent=permanent)

        self._emit(progress, total, total, "", freed)
        if not dry_run:
            self.db.add_freed_bytes(scan.scan_id, freed)
            self.db.add_audit(
                "clean",
                "cleanup",
                f"scan:{scan.scan_id}",
                "cancelled" if cancelled else ("ok" if not errors else "partial"),
                detail=f"{deleted} items, {freed} bytes, {skipped} skipped",
            )
        if skipped:
            logger.info("Cleanup skipped {} item(s)", skipped)
        return CleanReport(
            dry_run=dry_run,
            freed_bytes=freed,
            deleted=deleted,
            skipped=skipped,
            errors=tuple(errors),
            removed_ids=tuple(removed),
            restore_point=restore_result,
            cancelled=cancelled,
        )

    # ------------------------------------------------------------------
    def _restore_point_once(self) -> RestorePointResult:
        if self._restore_result is None:
            try:
                self._restore_result = self._restore_point_factory()
            except Exception as exc:  # pragma: no cover - factory is defensive
                logger.warning("Restore point factory failed: {}", exc)
                self._restore_result = RestorePointResult(
                    created=False, reason="runner_failed", details=str(exc)[:300]
                )
        return self._restore_result

    def _revalidate(self, item: CleanItem) -> str | None:
        verdict = self.scanner.policy.check_delete(item.path, require_exists=True)
        if not verdict.allowed:
            return verdict.reason
        if item.is_dir:
            tree = self.scanner.policy.check_tree(item.path)
            if not tree.allowed:
                return "tree_rejected"
        return self._changed_since_scan(item)

    @staticmethod
    def _changed_since_scan(item: CleanItem) -> str | None:
        """Finder suggestions are only valid while their premise still holds."""
        if item.category_id == "empty_dirs" and measure_tree(item.path)[1]:
            return "no_longer_empty"
        if item.category_id == "large" and item.path.stat().st_size != item.size_bytes:
            return "changed_since_scan"
        if item.category_id == "duplicates":
            keep = item.keep_path
            if keep is None or not keep.is_file():
                return "original_missing"
            digest = file_digest(item.path)
            if digest is None or digest != file_digest(keep):
                return "no_longer_duplicate"
        return None

    def _delete(self, item: CleanItem, *, permanent: bool) -> None:
        if permanent:
            if item.is_dir:
                shutil.rmtree(item.path)
            else:
                item.path.unlink()
            return
        self._trash(str(item.path))

    def _record_success(self, item: CleanItem, *, permanent: bool) -> None:
        self.db.add_action(
            "cleanup",
            str(item.path),
            payload={
                "category": item.category_id,
                "size_bytes": item.size_bytes,
                "files": item.file_count,
                "is_dir": item.is_dir,
                "permanent": permanent,
            },
            undo={"original_path": str(item.path), "recycle_bin": not permanent},
            status="applied",
            undoable=False,
        )
        self.db.add_audit(
            "clean",
            "delete_permanently" if permanent else "send2trash",
            str(item.path),
            "ok",
            detail=f"{item.size_bytes} bytes, {item.file_count} file(s)",
        )

    def _audit(self, event_type: str, action: str, path: Path, result: str, detail: str) -> None:
        self.db.add_audit(event_type, action, str(path), result, detail=detail[:300])

    @staticmethod
    def _emit(
        progress: CleanProgressCallback | None,
        done: int,
        total: int,
        current: str,
        freed: int,
    ) -> None:
        if progress is None:
            return
        try:
            progress(
                CleanProgress(
                    done=done,
                    total=total,
                    current=current,
                    freed_bytes=freed,
                )
            )
        except Exception:  # pragma: no cover - UI callback must not break cleanup
            logger.exception("Clean progress callback failed")


def _add_error(errors: list[str], text: str) -> None:
    if len(errors) < 100:
        errors.append(text)
