"""Disk space analyzer: what takes the room, what it is and whether it may go."""

from __future__ import annotations

from tidyai.analyzer.knowledge import FileInfo, describe
from tidyai.analyzer.scan import DiskNode, DiskScan, scan_tree
from tidyai.analyzer.service import AnalyzerService, DeleteCheck
from tidyai.analyzer.treemap import Rect, squarify

__all__ = [
    "AnalyzerService",
    "DeleteCheck",
    "DiskNode",
    "DiskScan",
    "FileInfo",
    "Rect",
    "describe",
    "scan_tree",
    "squarify",
]
