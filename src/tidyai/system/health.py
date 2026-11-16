"""Deterministic system health score (0-100).

Formula (weights sum to 100):

===========  ====  ==========================================================
Component    Max   Rule
===========  ====  ==========================================================
Free disk     30   Minimum free fraction across fixed volumes:
                   >=25 % → 30, >=15 % → 24, >=10 % → 18, >=5 % → 10, else 2.
RAM pressure  20   Used RAM: <=50 % → 20, <=70 % → 16, <=85 % → 10,
                   <=95 % → 4, else 0.
Startup       20   <=5 entries → 20, <=10 → 16, <=15 → 10,
                   <=20 → 5, else 0.
Junk          20   Junk size / total disk: <1 % → 20, <3 % → 15,
                   <5 % → 10, <10 % → 5, else 0.
                   No scan yet → 15 (neutral, recorded as "unknown").
SMART         10   All disks OK → 10, unknown → 7, warning → 4,
                   failing → 0.
===========  ====  ==========================================================

Bands: >=85 excellent, >=70 good, >=45 fair, otherwise poor.  A failing SMART
prediction caps the total at 40 regardless of other components.

The score is intentionally conservative: unknown data never produces a perfect
score, and a failing disk dominates the result.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from tidyai.system.models import HealthBand, SystemSnapshot

WEIGHTS: dict[str, int] = {
    "disk": 30,
    "ram": 20,
    "startup": 20,
    "junk": 20,
    "smart": 10,
}


class HealthComponent(BaseModel):
    model_config = ConfigDict(extra="ignore")

    key: str
    score: int
    max_score: int
    status: str
    detail: str = ""

    @property
    def fraction(self) -> float:
        if self.max_score <= 0:
            return 0.0
        return self.score / self.max_score


class HealthReport(BaseModel):
    model_config = ConfigDict(extra="ignore")

    score: int
    band: HealthBand
    components: list[HealthComponent] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)

    def component(self, key: str) -> HealthComponent | None:
        for item in self.components:
            if item.key == key:
                return item
        return None


def _band_for(score: int) -> HealthBand:
    if score >= 85:
        return "excellent"
    if score >= 70:
        return "good"
    if score >= 45:
        return "fair"
    return "poor"


def _disk_component(snapshot: SystemSnapshot) -> HealthComponent:
    percentages = [disk.free_pct for disk in snapshot.disks if disk.total_bytes > 0]
    if not percentages:
        return HealthComponent(
            key="disk",
            score=15,
            max_score=WEIGHTS["disk"],
            status="unknown",
            detail="No fixed disks detected",
        )
    minimum = min(percentages)
    if minimum >= 25:
        score = 30
    elif minimum >= 15:
        score = 24
    elif minimum >= 10:
        score = 18
    elif minimum >= 5:
        score = 10
    else:
        score = 2
    status = "good" if minimum >= 15 else "warn" if minimum >= 5 else "bad"
    return HealthComponent(
        key="disk",
        score=score,
        max_score=WEIGHTS["disk"],
        status=status,
        detail=f"{minimum:.1f}% free",
    )


def _ram_component(snapshot: SystemSnapshot) -> HealthComponent:
    usage = snapshot.memory.usage_pct
    if usage <= 50:
        score = 20
    elif usage <= 70:
        score = 16
    elif usage <= 85:
        score = 10
    elif usage <= 95:
        score = 4
    else:
        score = 0
    status = "good" if usage <= 70 else "warn" if usage <= 90 else "bad"
    return HealthComponent(
        key="ram",
        score=score,
        max_score=WEIGHTS["ram"],
        status=status,
        detail=f"{usage:.0f}% used",
    )


def _startup_component(count: int) -> HealthComponent:
    if count <= 5:
        score = 20
    elif count <= 10:
        score = 16
    elif count <= 15:
        score = 10
    elif count <= 20:
        score = 5
    else:
        score = 0
    status = "good" if count <= 10 else "warn" if count <= 20 else "bad"
    return HealthComponent(
        key="startup",
        score=score,
        max_score=WEIGHTS["startup"],
        status=status,
        detail=f"{count} entries",
    )


def _junk_component(junk_bytes: int | None, total_disk_bytes: int) -> HealthComponent:
    if junk_bytes is None:
        return HealthComponent(
            key="junk",
            score=15,
            max_score=WEIGHTS["junk"],
            status="unknown",
            detail="No scan yet",
        )
    ratio = 0.0 if total_disk_bytes <= 0 else 100.0 * junk_bytes / total_disk_bytes
    if ratio < 1:
        score = 20
    elif ratio < 3:
        score = 15
    elif ratio < 5:
        score = 10
    elif ratio < 10:
        score = 5
    else:
        score = 0
    status = "good" if ratio < 3 else "warn" if ratio < 10 else "bad"
    return HealthComponent(
        key="junk",
        score=score,
        max_score=WEIGHTS["junk"],
        status=status,
        detail=f"{ratio:.1f}% of disks",
    )


def _smart_component(snapshot: SystemSnapshot) -> HealthComponent:
    statuses = {disk.smart for disk in snapshot.disks}
    if "failing" in statuses:
        rating, score = "bad", 0
    elif "warning" in statuses:
        rating, score = "warn", 4
    elif statuses and statuses == {"ok"}:
        rating, score = "good", 10
    else:
        rating, score = "unknown", 7
    detail = {
        "good": "All disks healthy",
        "warn": "A disk reports a warning",
        "bad": "A disk reports imminent failure",
        "unknown": "SMART unavailable",
    }[rating]
    return HealthComponent(
        key="smart",
        score=score,
        max_score=WEIGHTS["smart"],
        status=rating,
        detail=detail,
    )


def compute_health(
    snapshot: SystemSnapshot,
    *,
    startup_count: int = 0,
    junk_bytes: int | None = None,
) -> HealthReport:
    """Compute the documented health score for a snapshot."""
    components = [
        _disk_component(snapshot),
        _ram_component(snapshot),
        _startup_component(startup_count),
        _junk_component(junk_bytes, snapshot.total_disk_bytes),
        _smart_component(snapshot),
    ]
    score = max(0, min(100, sum(item.score for item in components)))
    notes: list[str] = []
    if any(disk.smart == "failing" for disk in snapshot.disks):
        notes.append("Back up important data: a disk reports imminent failure.")
        score = min(score, 40)
    if snapshot.memory.usage_pct > 90:
        notes.append("Memory pressure is high; closing heavy applications will help.")
    if any(disk.free_pct < 5 for disk in snapshot.disks if disk.total_bytes):
        notes.append("A disk is almost full; Windows needs free space for updates.")
    return HealthReport(score=score, band=_band_for(score), components=components, notes=notes)
