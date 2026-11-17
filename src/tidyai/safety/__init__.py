"""The safety layer: allowlist, denylist, validation, undo and restore points.

This package is intentionally free of UI, scanner and AI imports.  Every
mutation in TidyAI must be approved by :class:`SafetyPolicy` first.
"""

from __future__ import annotations

from tidyai.safety.allowlist import Allowlist, RootDecision, normalize, validate_root
from tidyai.safety.denylist import Denylist, SystemPaths
from tidyai.safety.models import (
    ActionRequest,
    ActionType,
    ActionVerdict,
    PathVerdict,
    RejectReason,
    RiskLevel,
    TreeVerdict,
    most_conservative,
    normalise_path_text,
    parse_risk,
)
from tidyai.safety.restore_point import RestorePointResult, create_restore_point, is_admin
from tidyai.safety.undo import UndoKind, UndoRecord, UndoRegistry, UndoResult
from tidyai.safety.validator import (
    ALLOWED_POWER_PLANS,
    SafetyPolicy,
    validate_action,
    validate_actions,
    validate_power_plan_guid,
)
from tidyai.safety.verdicts import (
    is_selectable,
    merge_verdict,
    merge_verdict_map,
    summarize_risks,
)

__all__ = [
    "ALLOWED_POWER_PLANS",
    "ActionRequest",
    "ActionType",
    "ActionVerdict",
    "Allowlist",
    "Denylist",
    "PathVerdict",
    "RejectReason",
    "RestorePointResult",
    "RiskLevel",
    "RootDecision",
    "SafetyPolicy",
    "SystemPaths",
    "TreeVerdict",
    "UndoKind",
    "UndoRecord",
    "UndoRegistry",
    "UndoResult",
    "create_restore_point",
    "is_admin",
    "is_selectable",
    "merge_verdict",
    "merge_verdict_map",
    "most_conservative",
    "normalise_path_text",
    "normalize",
    "parse_risk",
    "summarize_risks",
    "validate_action",
    "validate_actions",
    "validate_power_plan_guid",
    "validate_root",
]
