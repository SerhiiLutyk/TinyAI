"""Execution of validated optimizer actions with undo records.

This package is the only place (besides the cleaner) that changes the system.
Every change is validated by :mod:`tidyai.safety`, audited and reversible.
"""

from __future__ import annotations

from tidyai.actions.context import assistant_context, system_summary
from tidyai.actions.diagnostics import Finding, diagnose
from tidyai.actions.optimizer import (
    ApplyReport,
    OptimizerService,
    OptimizerState,
    Recommendation,
    Recommendations,
)
from tidyai.actions.processes import close_application, is_protected, sample_processes
from tidyai.actions.startup import (
    RegistryBackend,
    StartupController,
    StartupError,
    WinRegistry,
)
from tidyai.actions.tweaks import TWEAKS, Tweak, TweakController

__all__ = [
    "TWEAKS",
    "ApplyReport",
    "Finding",
    "OptimizerService",
    "OptimizerState",
    "Recommendation",
    "Recommendations",
    "RegistryBackend",
    "StartupController",
    "StartupError",
    "Tweak",
    "TweakController",
    "WinRegistry",
    "assistant_context",
    "close_application",
    "diagnose",
    "is_protected",
    "sample_processes",
    "system_summary",
]
