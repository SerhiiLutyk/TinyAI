"""Top-process sampling for the optimizer request.

Only names, memory and CPU percentages leave this module — never command lines,
user names or window titles.
"""

from __future__ import annotations

import psutil
from pydantic import BaseModel, ConfigDict, Field


class ProcessInfo(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str
    ram_mb: int = 0
    cpu_pct: float = 0.0
    instances: int = 1


def _normalise(name: str) -> str:
    return name.strip().lower() or "unknown"


def top_processes(limit: int = 10) -> list[ProcessInfo]:
    """Aggregate processes by executable name, ranked by memory usage."""
    aggregated: dict[str, ProcessInfo] = {}
    for process in psutil.process_iter(["pid", "name", "memory_info", "cpu_percent"]):
        try:
            info = process.info
            raw_name = str(info.get("name") or "unknown")
            key = _normalise(raw_name)
            memory = info.get("memory_info")
            ram_mb = int(getattr(memory, "rss", 0) / (1024 * 1024)) if memory else 0
            cpu = float(info.get("cpu_percent") or 0.0)
            existing = aggregated.get(key)
            if existing is None:
                aggregated[key] = ProcessInfo(
                    name=raw_name,
                    ram_mb=ram_mb,
                    cpu_pct=round(cpu, 1),
                    instances=1,
                )
            else:
                existing.ram_mb += ram_mb
                existing.cpu_pct = round(existing.cpu_pct + cpu, 1)
                existing.instances += 1
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
        except Exception:  # pragma: no cover - defensive against odd drivers
            continue
    ranked = sorted(
        aggregated.values(),
        key=lambda item: (item.ram_mb, item.cpu_pct),
        reverse=True,
    )
    return ranked[: max(1, limit)]


class ProcessSummary(BaseModel):
    items: list[ProcessInfo] = Field(default_factory=list)
    total_ram_mb: int = 0
