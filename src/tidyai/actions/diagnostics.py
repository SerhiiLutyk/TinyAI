"""Measured findings: what slows this PC down, with the numbers behind it."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final, Literal

from tidyai.actions.programs import display_name
from tidyai.system.models import SystemSnapshot
from tidyai.system.processes import ProcessInfo
from tidyai.system.startup import StartupEntry

Severity = Literal["ok", "warn", "bad"]
#: Page section (or application page) where the finding can be dealt with.
Target = Literal["startup", "tweaks", "processes", "cleaner", "analyzer", "overview", ""]

_ORDER: Final[dict[str, int]] = {"bad": 0, "warn": 1, "ok": 2}
_GB = 1024**3


@dataclass(frozen=True)
class Finding:
    id: str
    severity: Severity
    values: Mapping[str, object] = field(default_factory=dict)
    target: Target = ""

    @property
    def title_key(self) -> str:
        return f"diag.{self.id}_{self.severity}_title"

    @property
    def detail_key(self) -> str:
        return f"diag.{self.id}_{self.severity}_detail"


def _pick(value: float, *, warn: float, bad: float) -> Severity:
    if value >= bad:
        return "bad"
    return "warn" if value >= warn else "ok"


def diagnose(
    snapshot: SystemSnapshot | None,
    *,
    startup: Sequence[StartupEntry] = (),
    processes: Sequence[ProcessInfo] = (),
    tweak_states: Mapping[str, bool] | None = None,
    recommended: Sequence[str] = (),
    junk_bytes: int | None = None,
) -> list[Finding]:
    """Return findings ordered from the most to the least urgent."""
    findings: list[Finding] = []
    if snapshot is not None:
        memory = snapshot.memory
        if memory.total_bytes:
            top = ", ".join(item.name for item in list(processes)[:3])
            findings.append(
                Finding(
                    "memory",
                    _pick(memory.usage_pct, warn=75, bad=88),
                    {
                        "percent": round(memory.usage_pct),
                        "total": round(memory.total_bytes / _GB),
                        "top": top or "—",
                    },
                    "processes",
                )
            )
        disks = [disk for disk in snapshot.disks if disk.total_bytes]
        if disks:
            fullest = min(disks, key=lambda disk: disk.free_pct)
            findings.append(
                Finding(
                    "disk",
                    _pick(100 - fullest.free_pct, warn=85, bad=93),
                    {
                        "drive": fullest.label or fullest.device,
                        "free": round(fullest.free_bytes / _GB),
                        "percent": round(fullest.free_pct),
                    },
                    "analyzer",
                )
            )
        if any(disk.smart in ("failing", "warning") for disk in snapshot.disks):
            findings.append(Finding("smart", "bad"))
        days = snapshot.os.uptime_seconds / 86400
        if days >= 3:
            findings.append(Finding("uptime", "warn" if days < 10 else "bad", {"days": int(days)}))

    enabled = [entry for entry in startup if entry.enabled]
    if enabled:
        heavy = [display_name(entry.name) for entry in enabled if entry.impact == "high"]
        findings.append(
            Finding(
                "startup",
                _pick(len(heavy), warn=2, bad=5),
                {
                    "count": len(enabled),
                    "heavy": len(heavy),
                    "names": ", ".join(heavy[:4]) or "—",
                },
                "startup",
            )
        )
    if tweak_states is not None and recommended:
        missing = [item for item in recommended if tweak_states.get(item) is False]
        findings.append(
            Finding(
                "tweaks",
                "warn" if missing else "ok",
                {"count": len(missing), "total": len(recommended)},
                "tweaks",
            )
        )
    if junk_bytes is not None:
        gigabytes = junk_bytes / _GB
        findings.append(
            Finding(
                "junk",
                _pick(gigabytes, warn=2, bad=10),
                {"size": f"{gigabytes:.1f}"},
                "cleaner",
            )
        )
    return sorted(findings, key=lambda finding: _ORDER[finding.severity])
