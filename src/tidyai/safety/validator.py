"""Path and action validation — the single gate before any mutation.

``SafetyPolicy.check_delete`` answers "may this exact path be removed?" and
``validate_action`` answers "may this optimizer action run?".  Both are pure,
deterministic and independent of the LLM.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from tidyai.safety.allowlist import (
    Allowlist,
    RootDecision,
    has_traversal,
    is_drive_root,
    is_unc,
    normalize,
    validate_root,
)
from tidyai.safety.denylist import Denylist, SystemPaths, is_within
from tidyai.safety.models import (
    ActionRequest,
    ActionType,
    ActionVerdict,
    PathVerdict,
    RejectReason,
    TreeVerdict,
)

FILE_ATTRIBUTE_REPARSE_POINT = 0x400
DEFAULT_MAX_TREE_ENTRIES = 20_000
#: The only findings inside a folder that an informed user may overrule.
#: System areas, credentials and cloud folders are never among them.
TOLERABLE = frozenset({str(RejectReason.VCS_METADATA), str(RejectReason.BROWSER_PROFILE)})

# Fixed, audited power-plan GUIDs.  Duplicated from system.power on purpose:
# the safety layer must not trust a value imported from the UI/system layer.
ALLOWED_POWER_PLANS: frozenset[str] = frozenset(
    {
        "381b4222-f694-41f0-9685-ff5bb260df2e",  # Balanced
        "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c",  # High performance
        "a1841308-3541-4fab-bc81-f71556f20b4a",  # Power saver
    }
)

_ACTION_PARAM_KEYS: dict[ActionType, frozenset[str]] = {
    ActionType.DISABLE_STARTUP_ENTRY: frozenset(),
    ActionType.SET_POWER_PLAN: frozenset({"guid"}),
    ActionType.CLEAR_CATEGORY: frozenset(),
    ActionType.SUGGEST_MANUAL: frozenset({"text"}),
    ActionType.APPLY_TWEAK: frozenset(),
}


_PROFILE_FOLDERS = frozenset(
    {"3d objects", "appdata", "downloads", "searches", "source", ".config", ".local"}
)
#: Folders in ``AppData`` that many programs and Windows itself share.
_SHARED_APPDATA = frozenset({"microsoft", "packages"})
_FILE_ATTRIBUTE_SYSTEM = 0x4


def _same(first: Path, second: Path) -> bool:
    return is_within(first, second) and is_within(second, first)


def _has_system(path: Path) -> bool:
    try:
        attributes = getattr(os.lstat(path), "st_file_attributes", 0)
    except OSError:
        return False
    return bool(attributes & _FILE_ATTRIBUTE_SYSTEM)


class SafetyPolicy:
    """Combines allowlist, denylist and reparse-point checks."""

    def __init__(
        self,
        allowed_roots: Iterable[Path | str] = (),
        *,
        system: SystemPaths | None = None,
        extra_protected: Iterable[Path] = (),
        denylist: Denylist | None = None,
    ) -> None:
        self.denylist = denylist or Denylist(system, extra_protected=extra_protected)
        self.allowlist = Allowlist()
        self._resolved_cache: tuple[tuple[Path, ...], list[Path]] | None = None
        self._rejected_roots: list[tuple[str, str]] = []
        for root in allowed_roots:
            self.add_root(root)

    @property
    def roots(self) -> tuple[Path, ...]:
        return self.allowlist.roots

    @property
    def rejected_roots(self) -> tuple[tuple[str, str], ...]:
        return tuple(self._rejected_roots)

    def add_root(self, root: Path | str) -> RootDecision:
        """Register a *trusted* root (shipped category definition).

        Trusted roots may live below soft-protected OS areas (for example
        ``C:/Windows/Temp``); hard deny rules still apply.
        """
        structural = validate_root(root)
        if not structural.accepted or structural.path is None:
            self._rejected_roots.append((str(root), structural.reason))
            return structural
        hard = self.denylist.hard_reason(structural.path)
        if hard is not None:
            decision = RootDecision(False, hard)
            self._rejected_roots.append((str(root), hard))
            return decision
        added = self.allowlist.add(structural.path)
        if not added.accepted:  # pragma: no cover - structural validation succeeded
            self._rejected_roots.append((str(root), added.reason))
        return added

    def add_user_root(self, root: Path | str) -> RootDecision:
        """Register a location typed in by the user.

        User roots are held to a stricter standard than shipped categories:
        they may not widen the blast radius to Windows, Program Files,
        ProgramData, the profile itself, its ancestors or the AppData roots.
        """
        structural = validate_root(root)
        if not structural.accepted or structural.path is None:
            self._rejected_roots.append((str(root), structural.reason))
            return structural
        hard = self.denylist.hard_reason(structural.path)
        if hard is not None:
            self._rejected_roots.append((str(root), hard))
            return RootDecision(False, hard)
        broad = self._too_broad_reason(structural.path)
        if broad is not None:
            self._rejected_roots.append((str(root), broad))
            return RootDecision(False, broad)
        added = self.allowlist.add(structural.path)
        if not added.accepted:  # pragma: no cover - structural validation succeeded
            self._rejected_roots.append((str(root), added.reason))
        return added

    def add_user_item(self, item: Path | str) -> RootDecision:
        """Register one file or folder the user picked inside a broad location.

        ``AppData\\Roaming`` or a drive root must not become allowed roots, but a
        single program's folder inside them may.  Only the item itself is added,
        and system items next to it stay refused.
        """
        structural = validate_root(item)
        if not structural.accepted or structural.path is None:
            self._rejected_roots.append((str(item), structural.reason))
            return structural
        path = structural.path
        reason = (
            self.denylist.hard_reason(path)
            or self._too_broad_reason(path)
            or self._system_item_reason(path)
        )
        if reason is not None:
            self._rejected_roots.append((str(item), reason))
            return RootDecision(False, reason)
        return self.allowlist.add(path)

    def _system_item_reason(self, path: Path) -> str | None:
        name = path.name.lower()
        parent = path.parent
        profile = self.denylist.system.user_profile
        # Windows keeps its own files in drive roots and in the profile.
        if name.startswith(("$", "ntuser")) or (parent.parent == parent and _has_system(path)):
            return str(RejectReason.SYSTEM_CRITICAL)
        # The standard folders of the profile are never removed as a whole.
        if _same(parent, profile) and name in _PROFILE_FOLDERS:
            return str(RejectReason.ROOT_TOO_BROAD)
        # Other accounts and the shared profile.
        if _same(parent, profile.parent):
            return str(RejectReason.ROOT_TOO_BROAD)
        appdata = profile / "AppData"
        shared = any(_same(parent, appdata / part) for part in ("Local", "LocalLow", "Roaming"))
        if shared and name in _SHARED_APPDATA:
            return str(RejectReason.ROOT_TOO_BROAD)
        return None

    def remove_root(self, root: Path | str) -> bool:
        return self.allowlist.remove(root)

    def _too_broad_reason(self, root: Path) -> str | None:
        soft = self.denylist.soft_reason(root)
        if soft is not None:
            return soft
        profile = self.denylist.system.user_profile
        if is_within(profile, root):
            return str(RejectReason.ROOT_TOO_BROAD)
        appdata = profile / "AppData"
        for broad in (appdata, appdata / "Local", appdata / "LocalLow", appdata / "Roaming"):
            if is_within(broad, root):
                return str(RejectReason.ROOT_TOO_BROAD)
        return None

    # ------------------------------------------------------------------
    def _reparse_component(self, path: Path) -> bool:
        """True when any existing component of ``path`` is a symlink/junction."""
        current = path
        while True:
            try:
                info = os.lstat(current)
            except OSError:
                pass
            else:
                attributes = getattr(info, "st_file_attributes", 0)
                if attributes & FILE_ATTRIBUTE_REPARSE_POINT:
                    return True
                if stat.S_ISLNK(info.st_mode):
                    return True
            parent = current.parent
            if parent == current:
                break
            current = parent
        return False

    def _resolved_roots(self) -> list[Path]:
        """Resolved allowlist roots, recomputed only when the roots change."""
        roots = self.allowlist.roots
        if self._resolved_cache is not None and self._resolved_cache[0] == roots:
            return self._resolved_cache[1]
        resolved: list[Path] = []
        for root in roots:
            try:
                resolved.append(root.resolve(strict=False))
            except OSError:  # pragma: no cover - exotic broken volumes
                resolved.append(root)
        self._resolved_cache = (roots, resolved)
        return resolved

    def check_path(self, path: Path | str, *, require_exists: bool = False) -> PathVerdict:
        raw = str(path).strip()
        if not raw:
            return PathVerdict.deny(RejectReason.EMPTY_PATH)
        if is_unc(raw):
            return PathVerdict.deny(RejectReason.NETWORK_PATH)
        if has_traversal(raw):
            return PathVerdict.deny(RejectReason.PATH_TRAVERSAL)
        if not Path(raw).is_absolute():
            return PathVerdict.deny(RejectReason.RELATIVE_PATH)

        lexical = normalize(raw)
        if is_drive_root(lexical):
            return PathVerdict.deny(RejectReason.DRIVE_ROOT)

        hard = self.denylist.hard_reason(lexical)
        if hard is not None:
            return PathVerdict.deny(hard)

        if not self.allowlist.roots:
            return PathVerdict.deny(RejectReason.NO_ALLOWED_ROOTS)
        if not self.allowlist.contains(lexical):
            return PathVerdict.deny(RejectReason.OUTSIDE_ALLOWLIST)

        try:
            resolved = lexical.resolve(strict=False)
        except OSError:  # pragma: no cover - malformed path on exotic volumes
            return PathVerdict.deny(RejectReason.PATH_MISSING)

        if not self.allowlist.contains_resolved(resolved):
            return PathVerdict.deny(RejectReason.SYMLINK_ESCAPE)

        if self._reparse_component(lexical):
            return PathVerdict.deny(RejectReason.REPARSE_POINT)

        hard_resolved = self.denylist.hard_reason(resolved)
        if hard_resolved is not None:
            return PathVerdict.deny(hard_resolved)

        soft = self.denylist.check(resolved, exceptions=self._resolved_roots())
        if soft is not None:
            return PathVerdict.deny(soft)

        if require_exists and not resolved.exists():
            return PathVerdict.deny(RejectReason.PATH_MISSING)
        return PathVerdict.allow(resolved)

    def check_delete(self, path: Path | str, *, require_exists: bool = False) -> PathVerdict:
        return self.check_path(path, require_exists=require_exists)

    def _child_reason(
        self,
        entry: os.DirEntry[str],
        path: Path,
        resolved: Path,
        exceptions: list[Path],
    ) -> str | None:
        """Validate a child of an already validated directory.

        The parent is inside the allowlist and has no reparse component, so a
        plain child resolves to ``resolved_parent / name`` and only the deny
        rules remain.  Anything that might be a link takes the full check.
        """
        try:
            info = entry.stat(follow_symlinks=False)
        except OSError:
            plain = False
        else:
            attributes = getattr(info, "st_file_attributes", 0)
            plain = not (attributes & FILE_ATTRIBUTE_REPARSE_POINT) and not stat.S_ISLNK(
                info.st_mode
            )
        if not plain:
            verdict = self.check_path(path)
            return None if verdict.allowed else verdict.reason
        return self.denylist.check(resolved, exceptions=exceptions)

    def check_tree(
        self,
        path: Path | str,
        *,
        max_entries: int = DEFAULT_MAX_TREE_ENTRIES,
        should_stop: Callable[[], bool] | None = None,
        tolerate: frozenset[str] = frozenset(),
    ) -> TreeVerdict:
        """Validate a directory tree before a recursive operation.

        Reparse points are never followed.  Locked entries become warnings (the
        cleaner skips them); protected entries reject the operation.

        ``tolerate`` names findings a user may accept after being told about them
        (only ``TOLERABLE`` ones count).  Such entries are still walked, so
        anything stricter below them is found.
        """
        root_verdict = self.check_delete(path)
        if not root_verdict.allowed:
            return TreeVerdict(
                allowed=False,
                checked=0,
                rejected=((str(path), root_verdict.reason),),
            )
        root_path = normalize(path)
        if root_path.is_file():
            return TreeVerdict(allowed=True, checked=1)

        rejected: list[tuple[str, str]] = []
        warnings: list[str] = []
        found: set[str] = set()
        accepted = tolerate & TOLERABLE
        checked = 0
        truncated = False
        exceptions = self._resolved_roots()
        resolved_root = root_verdict.resolved or root_path
        stack: list[tuple[Path, Path]] = [(root_path, resolved_root)]
        while stack:
            current, resolved_current = stack.pop()
            try:
                with os.scandir(current) as entries:
                    for entry in entries:
                        checked += 1
                        if checked > max_entries or (should_stop is not None and should_stop()):
                            truncated = True
                            break
                        entry_path = Path(entry.path)
                        resolved = resolved_current / entry_path.name
                        reason = self._child_reason(entry, entry_path, resolved, exceptions)
                        if reason in accepted:
                            found.add(reason)
                        elif reason is not None:
                            rejected.append((str(entry_path), reason))
                            continue
                        try:
                            is_dir = entry.is_dir(follow_symlinks=False)
                        except OSError:
                            is_dir = False
                        if is_dir:
                            stack.append((entry_path, resolved))
            except PermissionError:
                warnings.append(str(current))
            except OSError as exc:  # pragma: no cover - transient filesystem race
                warnings.append(f"{current}: {exc}")
            if truncated:
                break
        return TreeVerdict(
            allowed=not rejected and not truncated,
            checked=checked,
            rejected=tuple(rejected),
            warnings=tuple(warnings),
            truncated=truncated,
            tolerated=tuple(sorted(found)),
        )


def validate_power_plan_guid(guid: str) -> bool:
    return guid.strip().lower() in ALLOWED_POWER_PLANS


def _sanitize_text(value: Any, limit: int = 300) -> str:
    text = str(value or "").strip()
    cleaned = "".join(ch for ch in text if ch.isprintable() or ch in "\n\t")
    return cleaned[:limit]


def validate_action(
    request: ActionRequest,
    *,
    startup_scopes: Mapping[str, str] | None = None,
    category_ids: Iterable[str] | None = None,
    tweak_ids: Iterable[str] | None = None,
) -> ActionVerdict:
    """Validate one optimizer action against the strict whitelist."""
    scopes = startup_scopes or {}
    categories = set(category_ids or ())
    allowed_keys = _ACTION_PARAM_KEYS[request.type]
    unexpected = set(request.params) - allowed_keys
    if unexpected:
        return ActionVerdict(False, f"unexpected_params:{','.join(sorted(unexpected))}")

    if request.type is ActionType.DISABLE_STARTUP_ENTRY:
        if not request.target_id:
            return ActionVerdict(False, "missing_target")
        scope = scopes.get(request.target_id)
        if scope is None:
            return ActionVerdict(False, "unknown_startup_entry")
        if scope != "user":
            return ActionVerdict(False, "machine_scope_forbidden")
        return ActionVerdict(True, "allowed", request, {})

    if request.type is ActionType.SET_POWER_PLAN:
        guid = str(request.params.get("guid", "")).strip().lower()
        if not validate_power_plan_guid(guid):
            return ActionVerdict(False, "power_plan_not_allowed")
        return ActionVerdict(True, "allowed", request, {"guid": guid})

    if request.type is ActionType.APPLY_TWEAK:
        if request.target_id not in set(tweak_ids or ()):
            return ActionVerdict(False, "unknown_tweak")
        return ActionVerdict(True, "allowed", request, {})

    if request.type is ActionType.CLEAR_CATEGORY:
        if request.target_id not in categories:
            return ActionVerdict(False, "unknown_category")
        return ActionVerdict(True, "allowed", request, {})

    # suggest_manual is never executed; it is only displayed.
    text = _sanitize_text(request.params.get("text") or request.reason)
    if not text:
        return ActionVerdict(False, "empty_suggestion")
    return ActionVerdict(True, "allowed", request, {"text": text})


def validate_actions(
    requests: Iterable[ActionRequest],
    *,
    startup_scopes: Mapping[str, str] | None = None,
    category_ids: Iterable[str] | None = None,
    tweak_ids: Iterable[str] | None = None,
) -> list[ActionVerdict]:
    categories = tuple(category_ids or ())
    tweaks = tuple(tweak_ids or ())
    return [
        validate_action(
            request,
            startup_scopes=startup_scopes,
            category_ids=categories,
            tweak_ids=tweaks,
        )
        for request in requests
    ]
