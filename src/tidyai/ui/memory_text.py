"""One sentence about a finished cleanup, shared by the page and the tray mode."""

from __future__ import annotations

from tidyai.core.i18n import tr
from tidyai.core.utils import format_bytes
from tidyai.system.memory import MemoryResult


def describe(result: MemoryResult) -> str:
    if not result.done:
        return tr("memory.nothing_done")
    text = tr(
        "memory.result",
        size=format_bytes(result.freed),
        before=f"{result.before.percent:.0f}",
        after=f"{result.after.percent:.0f}",
    )
    if result.skipped:
        text += " " + tr("memory.skipped", count=len(result.skipped))
    if result.failed:
        names = ", ".join(tr(f"memory.region_{region}") for region, _ in result.failed)
        text += " " + tr("memory.failed_regions", names=names)
    return text
