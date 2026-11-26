"""PDF rendering with reportlab and a Cyrillic-capable Windows font."""

from __future__ import annotations

import os
from pathlib import Path
from xml.sax.saxutils import escape

from tidyai.core.i18n import tr
from tidyai.reports.data import ReportData

_FONTS = (("segoeui.ttf", "segoeuib.ttf"), ("arial.ttf", "arialbd.ttf"))


def _register_fonts() -> tuple[str, str]:
    """Return ``(regular, bold)``; Helvetica has no Cyrillic, so it is last."""
    from reportlab.pdfbase import pdfmetrics  # noqa: PLC0415
    from reportlab.pdfbase.ttfonts import TTFError, TTFont  # noqa: PLC0415

    folder = Path(os.environ.get("WINDIR") or r"C:\Windows") / "Fonts"
    for regular, bold in _FONTS:
        try:
            pdfmetrics.registerFont(TTFont("TidyRegular", str(folder / regular)))
            pdfmetrics.registerFont(TTFont("TidyBold", str(folder / bold)))
        except (OSError, TTFError):
            continue
        return "TidyRegular", "TidyBold"
    return "Helvetica", "Helvetica-Bold"


def write_pdf(data: ReportData, path: Path) -> Path:
    # reportlab is loaded on first use: it would slow every start-up otherwise.
    from reportlab.lib import colors  # noqa: PLC0415
    from reportlab.lib.pagesizes import A4, landscape  # noqa: PLC0415
    from reportlab.lib.styles import ParagraphStyle  # noqa: PLC0415
    from reportlab.lib.units import mm  # noqa: PLC0415
    from reportlab.platypus import (  # noqa: PLC0415
        Flowable,
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        Table,
    )

    path.parent.mkdir(parents=True, exist_ok=True)
    regular, bold = _register_fonts()
    body = ParagraphStyle("body", fontName=regular, fontSize=9, leading=12)
    cell = ParagraphStyle("cell", parent=body, fontSize=7.5, leading=9.5, wordWrap="CJK")
    head = ParagraphStyle("head", parent=cell, fontName=bold)
    title = ParagraphStyle("title", fontName=bold, fontSize=18, leading=24)
    heading = ParagraphStyle(
        "heading",
        fontName=bold,
        fontSize=12,
        leading=18,
        spaceBefore=10,
        textColor=colors.HexColor("#0B6E75"),
    )
    page = landscape(A4)
    width = page[0] - 30 * mm
    story: list[Flowable] = [
        Paragraph(escape(data.title), title),
        Paragraph(escape(tr("report.generated", date=data.generated_at)), body),
    ]
    for section in data.sections:
        story.append(Paragraph(escape(section.title), heading))
        for paragraph in section.paragraphs:
            story.append(Paragraph(escape(paragraph), body))
        if not section.headers:
            continue
        if not section.rows:
            story.append(Paragraph(escape(tr("report.no_data")), body))
            continue
        # The widest column (paths, values) gets the most room.
        lengths = [
            max(8, min(60, max(len(row[i]) for row in section.rows)))
            for i in range(len(section.headers))
        ]
        columns = [width * length / sum(lengths) for length in lengths]
        rows = [[Paragraph(escape(text), head) for text in section.headers]]
        rows += [[Paragraph(escape(text), cell) for text in row] for row in section.rows]
        table = Table(rows, colWidths=columns, repeatRows=1)
        table.setStyle(
            [
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#C9D3DA")),
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E6F2F2")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]
        )
        story += [Spacer(1, 3 * mm), table]
    SimpleDocTemplate(
        str(path),
        pagesize=page,
        leftMargin=15 * mm,
        rightMargin=15 * mm,
        topMargin=14 * mm,
        bottomMargin=14 * mm,
        title=data.title,
    ).build(story)
    return path
