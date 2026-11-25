"""Collect everything a report needs into format-independent sections."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from tidyai import __version__
from tidyai.core.db import Database
from tidyai.core.i18n import tr
from tidyai.core.utils import format_bytes, human_datetime, utc_now_iso
from tidyai.system.models import SystemSnapshot
from tidyai.system.startup import StartupEntry

_FINDINGS_LIMIT = 40
_ROWS_LIMIT = 60
# Rough sign-in cost per entry, used only as a documented estimate.
_IMPACT_SECONDS = {"high": 3.0, "medium": 1.0, "low": 0.3}


@dataclass(frozen=True)
class Section:
    title: str
    headers: tuple[str, ...] = ()
    rows: tuple[tuple[str, ...], ...] = ()
    paragraphs: tuple[str, ...] = ()


@dataclass(frozen=True)
class ReportData:
    title: str
    generated_at: str
    sections: tuple[Section, ...] = field(default=())


def capture_metrics(
    snapshot: SystemSnapshot, startup: Sequence[StartupEntry] = ()
) -> dict[str, Any]:
    """Comparable before/after numbers."""
    enabled = [entry for entry in startup if entry.enabled]
    return {
        "free_bytes": snapshot.total_free_bytes,
        "ram_used_pct": round(snapshot.memory.usage_pct, 1),
        "startup_count": len(enabled),
        "startup_delay_s": round(sum(_IMPACT_SECONDS[entry.impact] for entry in enabled), 1),
    }


def _metric_rows(
    before: dict[str, Any] | None, after: dict[str, Any] | None
) -> tuple[tuple[str, ...], ...]:
    rows = []
    for key, label in (
        ("free_bytes", "report.metric_free"),
        ("ram_used_pct", "report.metric_ram"),
        ("startup_count", "report.metric_startup"),
        ("startup_delay_s", "report.metric_delay"),
    ):
        cells = [tr(label)]
        for source in (before, after):
            value = None if source is None else source.get(key)
            if value is None:
                cells.append(tr("common.na"))
            elif key == "free_bytes":
                cells.append(format_bytes(value))
            else:
                cells.append(str(value))
        rows.append(tuple(cells))
    return tuple(rows)


def _hardware(snapshot: SystemSnapshot) -> Section:
    os_info = snapshot.os
    rows: list[tuple[str, ...]] = [
        (tr("dashboard.os"), f"{os_info.name} {os_info.version} ({os_info.build})"),
        (
            tr("dashboard.cpu"),
            f"{snapshot.cpu.model} ({snapshot.cpu.physical_cores}/{snapshot.cpu.logical_cores})",
        ),
        (tr("dashboard.ram"), format_bytes(snapshot.memory.total_bytes)),
        (tr("dashboard.gpu"), snapshot.primary_gpu.name),
        (
            tr("dashboard.motherboard"),
            f"{snapshot.motherboard.manufacturer} {snapshot.motherboard.product}".strip(),
        ),
    ]
    rows.extend(
        (
            f"{tr('dashboard.disks')} {disk.label}",
            f"{disk.media_type}, {format_bytes(disk.free_bytes)} / "
            f"{format_bytes(disk.total_bytes)}, SMART: {disk.smart}",
        )
        for disk in snapshot.disks
    )
    return Section(tr("report.hardware"), (tr("report.component"), tr("report.value")), tuple(rows))


def build_report(
    db: Database,
    snapshot: SystemSnapshot | None = None,
    startup: Sequence[StartupEntry] = (),
) -> ReportData:
    sections: list[Section] = []
    if snapshot is not None:
        sections.append(_hardware(snapshot))

    scans = db.list_scans(limit=_ROWS_LIMIT)
    freed = sum(scan.freed_bytes for scan in scans)
    actions = db.list_actions(limit=_ROWS_LIMIT)
    audit = db.list_audit(limit=_ROWS_LIMIT)
    sections.append(
        Section(
            tr("report.summary"),
            paragraphs=(
                tr("report.total_freed", size=format_bytes(freed)),
                tr("report.total_scans", count=len(scans)),
                tr("report.total_actions", count=len(actions)),
            ),
        )
    )

    after = None if snapshot is None else capture_metrics(snapshot, startup)
    sections.append(
        Section(
            tr("report.before_after"),
            (tr("report.metric"), tr("report.before"), tr("report.after")),
            _metric_rows(db.first_metrics("before"), after),
            (tr("report.delay_note"),),
        )
    )

    sections.append(
        Section(
            tr("report.scans"),
            (
                tr("history.col_date"),
                tr("history.col_status"),
                tr("cleaner.col_size"),
                tr("history.col_freed"),
            ),
            tuple(
                (
                    human_datetime(scan.started_at),
                    scan.status,
                    format_bytes(scan.total_size_bytes),
                    format_bytes(scan.freed_bytes),
                )
                for scan in scans
            ),
        )
    )

    latest = next((scan for scan in scans if scan.status == "complete"), None)
    if latest is not None:
        items = db.list_scan_items(latest.id, limit=_FINDINGS_LIMIT)
        sections.append(
            Section(
                tr("report.findings"),
                (
                    tr("cleaner.path"),
                    tr("cleaner.col_size"),
                    tr("report.ai_verdict"),
                    tr("report.final_verdict"),
                    tr("cleaner.col_reason"),
                ),
                tuple(
                    (
                        str(item["path"]),
                        format_bytes(item["size_bytes"]),
                        str(item["ai_verdict"] or "—"),
                        str(item["risk"]),
                        str(item["reason"] or ""),
                    )
                    for item in items
                ),
                (tr("report.merge_note"),),
            )
        )

    sections.append(
        Section(
            tr("report.changes"),
            (
                tr("history.col_date"),
                tr("history.col_action"),
                tr("history.col_target"),
                tr("history.col_status"),
            ),
            tuple((human_datetime(row.ts), row.kind, row.target, row.status) for row in actions),
        )
    )
    sections.append(
        Section(
            tr("history.tab_audit"),
            (
                tr("history.col_date"),
                tr("history.col_action"),
                tr("history.col_target"),
                tr("history.col_result"),
                tr("history.col_actor"),
            ),
            tuple(
                (human_datetime(row.ts), row.action, row.target, row.result, row.actor)
                for row in audit
            ),
        )
    )
    return ReportData(
        title=tr("report.title", version=__version__),
        generated_at=human_datetime(utc_now_iso()),
        sections=tuple(sections),
    )
