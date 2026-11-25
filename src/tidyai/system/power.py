"""Power plan discovery and switching.

Only plans from :data:`KNOWN_PLANS` may ever be activated; the GUID is checked
by the safety layer before ``powercfg`` is invoked.  Parsing is separated from
process execution so it can be unit-tested with captured, localized output.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable, Sequence

from pydantic import BaseModel, ConfigDict

from tidyai.core.utils import is_windows

_CREATE_NO_WINDOW = 0x08000000

KNOWN_PLANS: dict[str, str] = {
    "balanced": "381b4222-f694-41f0-9685-ff5bb260df2e",
    "high_performance": "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c",
    "power_saver": "a1841308-3541-4fab-bc81-f71556f20b4a",
    "ultimate_performance": "e9a42b02-d5df-448d-aa00-03f14749eb61",
}

PLAN_KEYS_BY_GUID: dict[str, str] = {guid.lower(): key for key, guid in KNOWN_PLANS.items()}

# ``powercfg`` translates the label before the GUID ("GUID схемы питания:"), so
# only the GUID itself and the optional name in parentheses are matched.
_GUID_RE = re.compile(
    r"\b([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12})\b\s*(?:\((.*)\))?"
)

Runner = Callable[[Sequence[str]], "subprocess.CompletedProcess[str] | None"]


class PowerPlan(BaseModel):
    model_config = ConfigDict(extra="ignore")

    guid: str
    name: str
    is_active: bool = False
    key: str = ""
    known: bool = False

    @property
    def display_key(self) -> str:
        if self.key:
            return f"power.plan_{self.key}"
        return self.name


def plan_key(guid: str) -> str:
    return PLAN_KEYS_BY_GUID.get(guid.lower(), "")


def parse_guid_line(line: str) -> tuple[str, str] | None:
    match = _GUID_RE.search(line)
    if not match:
        return None
    guid = match.group(1).lower()
    name = (match.group(2) or "").strip()
    return guid, name


def parse_active_plan(output: str) -> PowerPlan | None:
    for line in output.splitlines():
        parsed = parse_guid_line(line)
        if parsed is None:
            continue
        guid, name = parsed
        key = plan_key(guid)
        return PowerPlan(
            guid=guid,
            name=name or key.replace("_", " ").title() or "Unknown",
            is_active=True,
            key=key,
            known=bool(key),
        )
    return None


def parse_plan_list(output: str) -> list[PowerPlan]:
    plans: list[PowerPlan] = []
    for line in output.splitlines():
        parsed = parse_guid_line(line)
        if parsed is None:
            continue
        guid, name = parsed
        key = plan_key(guid)
        plans.append(
            PowerPlan(
                guid=guid,
                name=name or key.replace("_", " ").title() or "Unknown",
                is_active="*" in line,
                key=key,
                known=bool(key),
            )
        )
    return plans


def _default_runner(command: Sequence[str]) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            list(command),
            capture_output=True,
            text=True,
            # Console tools answer in the OEM code page, not the ANSI one.
            encoding="oem",
            errors="replace",
            timeout=15,
            creationflags=_CREATE_NO_WINDOW,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _decode(completed: subprocess.CompletedProcess[str] | None) -> str:
    if completed is None:
        return ""
    text = completed.stdout or ""
    if not text and completed.returncode != 0:
        text = completed.stderr or ""
    return text


def get_active_plan(runner: Runner | None = None) -> PowerPlan | None:
    if not is_windows():
        return None
    run = runner or _default_runner
    output = _decode(run(["powercfg", "/getactivescheme"]))
    return parse_active_plan(output) if output else None


def list_power_plans(runner: Runner | None = None) -> list[PowerPlan]:
    if not is_windows():
        return []
    run = runner or _default_runner
    output = _decode(run(["powercfg", "/list"]))
    plans = parse_plan_list(output) if output else []
    if plans and not any(plan.is_active for plan in plans):
        active = get_active_plan(run)
        if active:
            plans = [
                plan.model_copy(update={"is_active": plan.guid == active.guid}) for plan in plans
            ]
    return plans


def set_active_plan(guid: str, runner: Runner | None = None) -> tuple[bool, str]:
    """Activate a known plan.  The caller must validate ``guid`` first."""
    if not is_windows():
        return False, "Power plans are only supported on Windows."
    if guid.lower() not in PLAN_KEYS_BY_GUID:
        return False, "Unknown or disallowed power plan GUID."
    run = runner or _default_runner
    completed = run(["powercfg", "/setactive", guid.lower()])
    if completed is None:
        return False, "powercfg could not be started."
    if completed.returncode != 0:
        return False, (completed.stderr or "powercfg failed").strip()
    return True, "ok"
