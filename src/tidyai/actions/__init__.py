"""Execution of validated optimizer actions with undo records.

This package is the only place (besides the cleaner) that changes the system.
Every change is validated by :mod:`tidyai.safety`, audited and reversible.
"""

from __future__ import annotations

from tidyai.actions.context import assistant_context, system_summary
from tidyai.actions.optimizer import (
    ApplyReport,
    OptimizerService,
    OptimizerState,
    Recommendation,
    Recommendations,
)
from tidyai.actions.startup import (
    RegistryBackend,
    StartupController,
    StartupError,
    WinRegistry,
)

__all__ = [
    "ApplyReport",
    "OptimizerService",
    "OptimizerState",
    "Recommendation",
    "Recommendations",
    "RegistryBackend",
    "StartupController",
    "StartupError",
    "WinRegistry",
    "assistant_context",
    "system_summary",
]
