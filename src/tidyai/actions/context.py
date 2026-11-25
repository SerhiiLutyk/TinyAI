"""Compact, anonymised summaries shared with the advisory layer."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from tidyai.core.db import Database
from tidyai.system.models import SystemSnapshot
from tidyai.system.processes import ProcessInfo

_GB = 1024**3


def system_summary(snapshot: SystemSnapshot) -> dict[str, Any]:
    """Hardware facts without host names, serial numbers or volume labels."""
    os_info = snapshot.os
    return {
        "os": " ".join(part for part in (os_info.name, os_info.version) if part),
        "cpu": snapshot.cpu.model,
        "ram_gb": snapshot.memory.total_gb,
        "ram_used_pct": round(snapshot.memory.usage_pct),
        "gpu": snapshot.primary_gpu.name,
        "disks": [
            {
                "type": disk.media_type,
                "total_gb": round(disk.total_bytes / _GB),
                "free_gb": round(disk.free_bytes / _GB),
                "smart": disk.smart,
            }
            for disk in snapshot.disks
        ],
    }


def assistant_context(
    db: Database,
    snapshot: SystemSnapshot | None,
    *,
    startup_count: int | None = None,
    processes: Sequence[ProcessInfo] = (),
) -> dict[str, Any]:
    """Everything the chat assistant may know: aggregates only, no paths."""
    context: dict[str, Any] = {} if snapshot is None else system_summary(snapshot)
    if startup_count is not None:
        context["startup_count"] = startup_count
    if processes:
        context["processes_top"] = [
            {"name": item.name, "ram_mb": item.ram_mb} for item in list(processes)[:8]
        ]
    scan = next((row for row in db.list_scans(limit=20) if row.status == "complete"), None)
    if scan is not None:
        context["junk_gb"] = round(scan.total_size_bytes / _GB, 2)
        categories = scan.summary.get("categories", {})
        context["junk_categories_mb"] = {
            name: round(float(data.get("bytes", 0)) / 1024**2) for name, data in categories.items()
        }
    return context
