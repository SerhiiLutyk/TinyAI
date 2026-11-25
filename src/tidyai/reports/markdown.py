"""Markdown rendering.  Cell text is escaped: paths are untrusted data."""

from __future__ import annotations

from pathlib import Path

from tidyai.core.i18n import tr
from tidyai.reports.data import ReportData

_SPECIAL = ("\\", "|", "<", ">", "`", "*", "_", "[", "]", "#")


def escape(text: str) -> str:
    flat = " ".join(text.split())
    for char in _SPECIAL:
        flat = flat.replace(char, f"\\{char}")
    return flat


def render_markdown(data: ReportData) -> str:
    lines = [f"# {data.title}", "", tr("report.generated", date=data.generated_at), ""]
    for section in data.sections:
        lines += [f"## {section.title}", ""]
        for paragraph in section.paragraphs:
            lines += [paragraph, ""]
        if section.headers:
            if not section.rows:
                lines += [tr("report.no_data"), ""]
                continue
            lines.append("| " + " | ".join(section.headers) + " |")
            lines.append("|" + "---|" * len(section.headers))
            lines += ["| " + " | ".join(escape(c) for c in row) + " |" for row in section.rows]
            lines.append("")
    return "\n".join(lines)


def write_markdown(data: ReportData, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_markdown(data), encoding="utf-8")
    return path
