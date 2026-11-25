"""Coursework-ready reports in Markdown and PDF."""

from __future__ import annotations

from tidyai.reports.data import ReportData, Section, build_report, capture_metrics
from tidyai.reports.markdown import render_markdown, write_markdown
from tidyai.reports.pdf import write_pdf

__all__ = [
    "ReportData",
    "Section",
    "build_report",
    "capture_metrics",
    "render_markdown",
    "write_markdown",
    "write_pdf",
]
