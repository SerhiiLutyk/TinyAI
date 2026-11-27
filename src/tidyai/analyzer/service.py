"""Facts about a chosen item and the only way the analyzer may remove it."""

from __future__ import annotations

import os
import shutil
import stat
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from send2trash import send2trash

from tidyai.analyzer.knowledge import FileInfo, describe
from tidyai.analyzer.scan import DiskNode
from tidyai.core.db import Database
from tidyai.core.recyclebin import recycle_block_reason
from tidyai.safety import RiskLevel, SafetyPolicy
from tidyai.safety.denylist import is_within
from tidyai.safety.validator import TOLERABLE

_PARENTS_SHARED = 3


#: A folder picked by hand may be large; it is still checked entry by entry.
MAX_CHECKED_ENTRIES = 2_000_000


@dataclass(frozen=True)
class DeleteCheck:
    allowed: bool
    reason: str = ""
    #: Things inside the folder the user must be told about before agreeing.
    warnings: tuple[str, ...] = ()


def _clear_read_only(function: Callable[..., Any], path: str, error: BaseException) -> None:
    """Retry once without the read-only flag (Git objects carry it)."""
    if not isinstance(error, PermissionError):
        raise error
    os.chmod(path, stat.S_IWRITE)  # noqa: PTH101 - the path comes from rmtree
    function(path)


def remove_forever(path: Path) -> None:
    """Delete a file or a folder.  Links are removed, never followed."""
    if path.is_dir():
        shutil.rmtree(path, onexc=_clear_read_only)
        return
    try:
        path.unlink()
    except PermissionError:
        path.chmod(stat.S_IWRITE)
        path.unlink()


class AnalyzerService:
    def __init__(
        self,
        db: Database,
        *,
        policy_factory: Callable[[], SafetyPolicy] = SafetyPolicy,
        trash: Callable[[str], None] | None = None,
        recycle_guard: Callable[[Path, int], str | None] = recycle_block_reason,
        remover: Callable[[Path], None] = remove_forever,
    ) -> None:
        self.db = db
        self._policy_factory = policy_factory
        self._trash = trash
        self._recycle_guard = recycle_guard
        self._remover = remover

    # ------------------------------------------------------------------
    def info(self, node: DiskNode) -> FileInfo:
        return describe(node.path, is_dir=node.is_dir)

    def facts(self, node: DiskNode, language: str) -> dict[str, Any]:
        """What the assistant is told: names and sizes, never file contents."""
        info = self.info(node)
        age = None
        if node.modified:
            age = max(0, int((time.time() - node.modified) / 86400))
        parents = list(node.path.parent.parts[1:])[-_PARENTS_SHARED:]
        # The Windows account name is the folder right below "Users".
        full = node.path.parent.parts
        for index, part in enumerate(full[:-1]):
            if part.lower() == "users":
                account = full[index + 1]
                parents = ["<USER>" if item == account else item for item in parents]
        return {
            "name": node.name,
            "parents": parents,
            "is_folder": node.is_dir,
            "extension": node.extension,
            "size_mb": round(node.size / 1024**2, 1),
            "files": node.files,
            "last_modified_days": age,
            "rule_verdict": info.risk.value,
            "rule_note": info.text(language),
        }

    # ------------------------------------------------------------------
    def check_delete(self, node: DiskNode, *, permanent: bool = False) -> DeleteCheck:
        """May this item be removed?  Deterministic and final."""
        if self.db.kept_paths().protects(node.path):
            return DeleteCheck(False, "user_keep")
        if self.info(node).risk is RiskLevel.KEEP:
            return DeleteCheck(False, "rule_keep")
        policy = self._policy_factory()
        root = policy.add_user_root(node.path.parent)
        if not root.accepted:
            # The folder around it is too broad; ask about this one item only.
            root = policy.add_user_item(node.path)
            if not root.accepted:
                return DeleteCheck(False, root.reason)
        verdict = policy.check_delete(node.path, require_exists=True)
        if not verdict.allowed:
            return DeleteCheck(False, verdict.reason)
        warnings: tuple[str, ...] = ()
        if node.is_dir:
            tree = policy.check_tree(
                node.path,
                max_entries=MAX_CHECKED_ENTRIES,
                tolerate=self._tolerable(node.path, policy),
            )
            if not tree.allowed:
                return DeleteCheck(
                    False, tree.rejected[0][1] if tree.rejected else "too_many_entries"
                )
            warnings = tree.tolerated
        if not permanent:
            blocked = self._recycle_guard(node.path, node.size)
            if blocked is not None:
                return DeleteCheck(False, blocked)
        return DeleteCheck(True, warnings=warnings)

    @staticmethod
    def _tolerable(path: Path, policy: SafetyPolicy) -> frozenset[str]:
        """Browser-like folders count as copies only far from where browsers live."""
        profile = policy.denylist.system.user_profile
        live = is_within(profile / "AppData", path)
        # Any account's AppData, not only the current one.
        if is_within(path, profile.parent):
            inside = path.parts[len(profile.parent.parts) :]
            live = live or "appdata" in (part.lower() for part in inside)
        return frozenset({"vcs_metadata"}) if live else TOLERABLE

    # ------------------------------------------------------------------
    def delete_permanently(self, node: DiskNode) -> DeleteCheck:
        """Re-check, delete for good and audit.  The caller has asked the user."""
        check = self.check_delete(node, permanent=True)
        target = str(node.path)
        if not check.allowed:
            self.db.add_audit(
                "analyzer", "delete_permanently", target, "blocked", detail=check.reason
            )
            return check
        try:
            self._remover(node.path)
        except OSError as exc:
            self.db.add_audit(
                "analyzer", "delete_permanently", target, "failed", detail=str(exc)[:300]
            )
            return DeleteCheck(False, "partly_deleted" if node.is_dir else "in_use")
        self.db.add_action(
            "cleanup",
            target,
            payload={"category": "analyzer", "size_bytes": node.size, "permanent": True},
            undo={"original_path": target, "recycle_bin": False},
            undoable=False,
        )
        self.db.add_audit(
            "analyzer", "delete_permanently", target, "ok", detail=f"{node.size} bytes"
        )
        return check

    def recycle(self, node: DiskNode) -> DeleteCheck:
        """Re-check, move to the Recycle Bin and audit.  Never permanent."""
        check = self.check_delete(node)
        target = str(node.path)
        if not check.allowed:
            self.db.add_audit("analyzer", "send2trash", target, "blocked", detail=check.reason)
            return check
        try:
            (self._trash or send2trash)(target)
        except Exception as exc:
            self.db.add_audit("analyzer", "send2trash", target, "failed", detail=str(exc)[:300])
            return DeleteCheck(False, "in_use")
        self.db.add_action(
            "cleanup",
            target,
            payload={"category": "analyzer", "size_bytes": node.size},
            undo={"original_path": target, "recycle_bin": True},
            undoable=False,
        )
        self.db.add_audit("analyzer", "send2trash", target, "ok", detail=f"{node.size} bytes")
        return check
