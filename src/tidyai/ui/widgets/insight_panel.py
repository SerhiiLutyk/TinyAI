"""The "AI analysis" tab of the disk page: what to delete and what is largest."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QTreeWidgetItem, QVBoxLayout, QWidget
from qfluentwidgets import FluentIcon, PrimaryPushButton, PushButton, TreeWidget

from tidyai.ai.models import Advice, Candidate
from tidyai.analyzer import DiskNode
from tidyai.analyzer.insight import Finding
from tidyai.core.i18n import tr
from tidyai.core.utils import format_bytes
from tidyai.safety import RiskLevel
from tidyai.ui.theme import RISK_ICONS, SPACE_S
from tidyai.ui.widgets.cards import Label, translated

#: Items named in the "takes the most space" sentence.
_NAMED = 3
_ORDER = {RiskLevel.SAFE: 0, RiskLevel.REVIEW: 1, RiskLevel.KEEP: 2}


@dataclass(frozen=True)
class Row:
    node: DiskNode
    risk: RiskLevel
    note: str


def candidates_for(findings: list[Finding]) -> list[Candidate]:
    return [
        Candidate(
            id=f"n{index}",
            label=item.node.name[:160] or "item",
            folder=str(item.node.path.parent)[-160:],
            size_bytes=item.node.size,
            file_count=item.node.files,
            rule_risk=item.risk,
        )
        for index, item in enumerate(findings)
    ]


def merge(findings: list[Finding], advice: Advice) -> list[Row]:
    """Rule findings with the model's verdict (never looser) and its reason."""
    rows: list[Row] = []
    for index, item in enumerate(findings):
        verdict = advice.verdicts.get(f"n{index}")
        risk, note = item.risk, item.note
        if advice.used and verdict is not None:
            risk = verdict.final_risk
            # The offline mock only repeats generic phrases.
            if verdict.reason and advice.provider != "mock":
                note = f"{note} {tr('analyzer.ai_says', text=verdict.reason)}"
        rows.append(Row(item.node, risk, note))
    rows.sort(key=lambda row: (_ORDER[row.risk], -row.node.size))
    return rows


def outer_size(nodes: list[DiskNode]) -> int:
    """Total size without counting anything inside another listed folder."""
    marked = {id(node) for node in nodes}
    total = 0
    for node in nodes:
        parent = node.parent
        while parent is not None and id(parent) not in marked:
            parent = parent.parent
        if parent is None:
            total += node.size
    return total


class InsightPanel(QWidget):
    analyze_requested = Signal()
    select_safe_requested = Signal()

    def __init__(self, table: TreeWidget, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("transparent")
        self.table = table
        self.folder: DiskNode | None = None
        self.rows: list[Row] = []
        self.advice: Advice | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SPACE_S)
        buttons = QHBoxLayout()
        self.run_button = translated(
            PrimaryPushButton(FluentIcon.ROBOT, ""), "analyzer.insight_run"
        )
        self.run_button.clicked.connect(lambda: self.analyze_requested.emit())  # noqa: PLW0108
        self.safe_button = translated(PushButton(FluentIcon.ACCEPT, ""), "analyzer.insight_select")
        self.safe_button.clicked.connect(lambda: self.select_safe_requested.emit())  # noqa: PLW0108
        buttons.addWidget(self.run_button)
        buttons.addWidget(self.safe_button)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        self.summary = Label(role="body", wrap=True)
        self.summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.summary)
        layout.addWidget(table, 1)
        self.clear()

    def clear(self) -> None:
        self.folder = None
        self.rows = []
        self.advice = None
        self.table.clear()
        self.summary.setText(tr("analyzer.insight_hint"))
        self.safe_button.setEnabled(False)
        self.set_waiting(False)

    def set_waiting(self, waiting: bool) -> None:
        self.run_button.setEnabled(not waiting)
        self.run_button.setText(tr("assistant.thinking" if waiting else "analyzer.insight_run"))

    def show_result(self, folder: DiskNode, rows: list[Row], advice: Advice) -> None:
        self.folder, self.rows, self.advice = folder, rows, advice
        self.table.clear()
        for row in rows:
            relative = self._relative(row.node, folder)
            item = QTreeWidgetItem(
                [
                    relative,
                    format_bytes(row.node.size),
                    f"{RISK_ICONS[row.risk.value]} {tr(f'risk.{row.risk.value}')}",
                    row.note,
                ]
            )
            item.setData(0, Qt.ItemDataRole.UserRole, row.node)
            item.setToolTip(0, str(row.node.path))
            item.setToolTip(3, row.note)
            self.table.addTopLevelItem(item)
        self.set_waiting(False)
        self.retell()

    @staticmethod
    def _relative(node: DiskNode, folder: DiskNode) -> str:
        names: list[str] = []
        step: DiskNode | None = node
        while step is not None and step is not folder:
            names.append(step.name)
            step = step.parent
        return "\\".join(reversed(names))

    def safe_nodes(self) -> list[DiskNode]:
        return [row.node for row in self.rows if row.risk is RiskLevel.SAFE]

    def forget(self, gone: Mapping[int, object]) -> None:
        """Drop rows of deleted items; ``gone`` maps ``id(node)``."""
        for index in range(self.table.topLevelItemCount() - 1, -1, -1):
            node = self.table.topLevelItem(index).data(0, Qt.ItemDataRole.UserRole)
            if id(node) in gone:
                self.table.takeTopLevelItem(index)
        self.rows = [row for row in self.rows if id(row.node) not in gone]
        if self.folder is not None:
            self.retell()

    def retell(self) -> None:
        """The sentences above the table; figures are computed, not generated."""
        if self.folder is None or self.advice is None:
            self.summary.setText(tr("analyzer.insight_hint"))
            return
        safe = self.safe_nodes()
        self.safe_button.setEnabled(bool(safe))
        top = sorted(self.rows, key=lambda row: -row.node.size)[:_NAMED]
        names = ", ".join(
            f"{self._relative(row.node, self.folder)} ({format_bytes(row.node.size)})"
            for row in top
        )
        lines = [
            tr("analyzer.insight_largest", names=names or "—"),
            tr(
                "analyzer.insight_safe",
                count=len(safe),
                size=format_bytes(outer_size(safe)),
            )
            if safe
            else tr("analyzer.insight_none"),
        ]
        if self.advice.used and self.advice.summary and self.advice.provider != "mock":
            lines.append(tr("analyzer.ai_says", text=self.advice.summary))
        elif not self.advice.used:
            lines.append(tr("analyzer.insight_offline"))
        self.summary.setText("\n".join(lines))
