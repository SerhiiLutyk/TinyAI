"""Best-effort System Restore checkpoint before the first change of a session.

Creating a restore point requires administrator rights and System Protection to
be enabled.  TidyAI never launches the whole app elevated; this helper reports a
clear, non-fatal failure so the optimizer can continue with reversible actions
only.
"""

from __future__ import annotations

import ctypes
import subprocess
import sys
from collections.abc import Callable, Sequence

from loguru import logger
from pydantic import BaseModel, ConfigDict

_CREATE_NO_WINDOW = 0x08000000
_MAX_DESCRIPTION = 60

Runner = Callable[[Sequence[str], float], "subprocess.CompletedProcess[str] | None"]


class RestorePointResult(BaseModel):
    model_config = ConfigDict(extra="ignore")

    created: bool = False
    reason: str = "unknown"
    details: str = ""

    @property
    def available(self) -> bool:
        return self.created


def is_admin() -> bool:
    if sys.platform != "win32":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # pragma: no cover - defensive
        return False


def sanitize_description(description: str) -> str:
    cleaned = "".join(ch for ch in description if ch.isalnum() or ch in " -_().")
    cleaned = " ".join(cleaned.split())
    return cleaned[:_MAX_DESCRIPTION] or "TidyAI checkpoint"


def _default_runner(
    command: Sequence[str], timeout: float
) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            list(command),
            capture_output=True,
            text=True,
            timeout=timeout,
            creationflags=_CREATE_NO_WINDOW,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("Restore point command failed: {}", exc)
        return None


def create_restore_point(
    description: str = "TidyAI checkpoint",
    *,
    runner: Runner | None = None,
    admin_checker: Callable[[], bool] | None = None,
    timeout: float = 120.0,
) -> RestorePointResult:
    if sys.platform != "win32":
        return RestorePointResult(created=False, reason="unsupported_os")
    check = admin_checker or is_admin
    try:
        elevated = check()
    except Exception:  # pragma: no cover - defensive
        elevated = False
    if not elevated:
        return RestorePointResult(created=False, reason="admin_required")
    safe_description = sanitize_description(description)
    script = (
        "[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
        f"Checkpoint-Computer -Description '{safe_description}' "
        "-RestorePointType 'MODIFY_SETTINGS' -ErrorAction Stop"
    )
    command = [
        "powershell",
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-Command",
        script,
    ]
    run = runner or _default_runner
    completed = run(command, timeout)
    if completed is None:
        return RestorePointResult(created=False, reason="runner_failed")
    if completed.returncode != 0:
        details = (completed.stderr or completed.stdout or "").strip()[:400]
        return RestorePointResult(created=False, reason="checkpoint_failed", details=details)
    logger.info("System Restore point created: {}", safe_description)
    return RestorePointResult(created=True, reason="created", details=safe_description)
