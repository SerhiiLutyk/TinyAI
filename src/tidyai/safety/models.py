"""Typed building blocks of the safety layer (no Qt, no AI dependencies)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class RiskLevel(StrEnum):
    SAFE = "safe"
    REVIEW = "review"
    KEEP = "keep"


_RISK_ORDER: dict[RiskLevel, int] = {
    RiskLevel.SAFE: 0,
    RiskLevel.REVIEW: 1,
    RiskLevel.KEEP: 2,
}


def parse_risk(value: str | RiskLevel | None) -> RiskLevel | None:
    if value is None:
        return None
    if isinstance(value, RiskLevel):
        return value
    try:
        return RiskLevel(value.strip().lower())
    except ValueError:
        return None


def most_conservative(*levels: RiskLevel | None) -> RiskLevel:
    """Return the riskiest level; unknown (``None``) values are ignored."""
    known = [level for level in levels if level is not None]
    if not known:
        return RiskLevel.REVIEW
    return max(known, key=lambda level: _RISK_ORDER[level])


class RejectReason(StrEnum):
    EMPTY_PATH = "empty_path"
    RELATIVE_PATH = "relative_path"
    PATH_TRAVERSAL = "path_traversal"
    NETWORK_PATH = "network_path"
    DRIVE_ROOT = "drive_root"
    NO_ALLOWED_ROOTS = "no_allowed_roots"
    OUTSIDE_ALLOWLIST = "outside_allowlist"
    SYMLINK_ESCAPE = "symlink_escape"
    REPARSE_POINT = "reparse_point"
    WINDOWS_DIR = "windows_dir"
    PROGRAM_FILES = "program_files"
    PROGRAM_DATA = "program_data"
    RECYCLE_BIN = "recycle_bin"
    SYSTEM_VOLUME = "system_volume"
    SYSTEM_CRITICAL = "system_critical"
    USER_PROFILE_ROOT = "user_profile_root"
    PROTECTED_USER_FOLDER = "protected_user_folder"
    CLOUD_SYNC = "cloud_sync"
    VCS_METADATA = "vcs_metadata"
    CREDENTIALS = "credentials"
    BROWSER_PROFILE = "browser_profile"
    PATH_MISSING = "path_missing"
    TOO_MANY_ENTRIES = "too_many_entries"
    ROOT_TOO_BROAD = "root_too_broad"


@dataclass(frozen=True)
class PathVerdict:
    allowed: bool
    reason: str
    resolved: Path | None = None
    detail: str = ""

    @classmethod
    def allow(cls, resolved: Path) -> PathVerdict:
        return cls(allowed=True, reason="allowed", resolved=resolved)

    @classmethod
    def deny(cls, reason: RejectReason | str, detail: str = "") -> PathVerdict:
        return cls(allowed=False, reason=str(reason), detail=detail)


@dataclass(frozen=True)
class TreeVerdict:
    allowed: bool
    checked: int
    rejected: tuple[tuple[str, str], ...] = ()
    warnings: tuple[str, ...] = ()
    truncated: bool = False
    #: Reasons that were found but that the caller will put before the user.
    tolerated: tuple[str, ...] = ()

    def summary(self) -> str:
        if self.allowed:
            return f"{self.checked} entries within allowed roots"
        if self.rejected:
            first_path, first_reason = self.rejected[0]
            return f"{len(self.rejected)} rejected entries; first: {first_reason} ({first_path})"
        return "Tree could not be fully inspected"


class ActionType(StrEnum):
    DISABLE_STARTUP_ENTRY = "disable_startup_entry"
    SET_POWER_PLAN = "set_power_plan"
    SUGGEST_MANUAL = "suggest_manual"
    CLEAR_CATEGORY = "clear_category"
    APPLY_TWEAK = "apply_tweak"


class ActionRequest(BaseModel):
    """An AI-recommended action.  Parsed strictly before any validation."""

    model_config = ConfigDict(extra="forbid")

    type: ActionType
    target_id: str = Field(default="", max_length=200)
    params: dict[str, Any] = Field(default_factory=dict)
    reason: str = Field(default="", max_length=600)

    @field_validator("params", mode="before")
    @classmethod
    def _params_mapping(cls, value: Any) -> dict[str, Any]:
        if value is None:
            return {}
        if not isinstance(value, dict):
            raise ValueError("params must be an object")
        return value

    @field_validator("target_id", "reason", mode="before")
    @classmethod
    def _no_control_chars(cls, value: Any) -> str:
        text = str(value or "")
        cleaned = "".join(ch for ch in text if ch.isprintable() or ch in "\n\t")
        return cleaned[:600]


@dataclass(frozen=True)
class ActionVerdict:
    allowed: bool
    reason: str
    action: ActionRequest | None = None
    sanitized_params: dict[str, Any] | None = None


def normalise_path_text(path: Path | str) -> str:
    return os.path.normcase(os.path.abspath(str(path)))  # noqa: PTH100
