"""Settings card of the local model: train it, read its exam, switch it on."""

from __future__ import annotations

from typing import cast

from PySide6.QtCore import QThreadPool
from PySide6.QtWidgets import QHBoxLayout, QWidget
from qfluentwidgets import FluentIcon, PrimaryPushButton, PushButton, SwitchButton

from tidyai.core.container import Services
from tidyai.core.i18n import tr
from tidyai.core.utils import format_count, human_datetime
from tidyai.ml import Report
from tidyai.ml.labeling import Candidate, candidates
from tidyai.ui.theme import SPACE_M
from tidyai.ui.widgets.cards import Card, Label, translated
from tidyai.ui.widgets.labeling_dialog import LabelingDialog
from tidyai.ui.widgets.workers import Worker


def describe_report(report: Report) -> str:
    """The exam in plain sentences, including what it does not prove."""
    lines = [
        tr(
            "ml.data",
            total=format_count(report.total),
            scans=format_count(report.from_scans),
            mine=format_count(report.from_user),
            disk=format_count(report.from_disk),
        )
    ]
    if report.disk_tested:
        lines.append(
            tr(
                "ml.disk_exam",
                tested=format_count(report.disk_tested),
                accuracy=f"{report.disk_accuracy:.1%}",
                share=f"{report.disk_dangerous:.1%}",
                alarms=f"{report.disk_false_alarms:.1%}",
            )
        )
    if not report.tested:
        return "\n".join([*lines, tr("ml.too_few")])
    lines.append(
        tr(
            "ml.exam",
            tested=format_count(report.tested),
            accuracy=f"{report.accuracy:.1%}",
            baseline=f"{report.baseline:.1%}",
        )
    )
    if report.risky_tested:
        lines.append(
            tr(
                "ml.dangerous",
                share=f"{report.dangerous:.1%}",
                count=format_count(report.risky_tested),
            )
        )
    lines.append(tr("ml.alarms", share=f"{report.false_alarms:.1%}"))
    if report.weak:
        lines.insert(0, tr("ml.weak"))
    if not report.from_user and not report.from_disk:
        lines.append(tr("ml.no_keep"))
    if report.user_accuracy >= 0:
        lines.append(
            tr(
                "ml.compared",
                count=report.user_tested,
                model=f"{report.user_accuracy:.0%}",
                rules=f"{report.rules_accuracy:.0%}",
            )
        )
    else:
        lines.append(tr("ml.imitates"))
    return "\n".join(lines)


class LocalMLCard(Card):
    def __init__(self, services: Services, parent: QWidget | None = None) -> None:
        super().__init__(parent, padding=22)
        self.services = services
        self._training = False
        self.content.setSpacing(SPACE_M)
        self.content.addWidget(Label("ml.title", "heading"))
        self.content.addWidget(Label("ml.hint", "caption", wrap=True))
        self.status = Label(role="body", wrap=True)
        self.content.addWidget(self.status)
        row = QHBoxLayout()
        row.setSpacing(SPACE_M)
        self.train_button = translated(PrimaryPushButton(FluentIcon.EDUCATION, ""), "ml.train")
        self.train_button.clicked.connect(self.train)
        row.addWidget(self.train_button)
        self.label_button = translated(PushButton(FluentIcon.EDIT, ""), "label.open")
        self.label_button.clicked.connect(self.label_examples)
        row.addWidget(self.label_button)
        row.addStretch(1)
        row.addWidget(Label("ml.use", "body"))
        self.use_switch = SwitchButton()
        self.use_switch.setOnText("")
        self.use_switch.setOffText("")
        self.use_switch.checkedChanged.connect(self._on_use)
        row.addWidget(self.use_switch)
        self.content.addLayout(row)

    def refresh(self) -> None:
        model = self.services.get_model()
        report = model.report
        if self._training:
            text = tr("ml.training")
        elif model.trained and report is not None:
            stamp = tr("ml.trained_at", time=human_datetime(report.trained_at))
            text = f"{stamp}\n{describe_report(report)}"
        else:
            text = tr("ml.untrained", mine=format_count(len(self.services.db.list_decisions())))
        self.status.setText(text)
        self.train_button.setEnabled(not self._training)
        self.use_switch.blockSignals(True)
        self.use_switch.setChecked(self.services.config.ml.enabled and model.trained)
        self.use_switch.blockSignals(False)
        self.use_switch.setEnabled(model.trained)

    def _on_use(self, checked: bool) -> None:
        self.services.config.ml.enabled = checked
        self.services.save()

    def train(self) -> None:
        if self._training:
            return
        self._training = True
        self.refresh()
        worker = Worker(self.services.get_model().train)
        worker.signals.finished.connect(self._on_trained)
        worker.signals.failed.connect(self._on_failed)
        QThreadPool.globalInstance().start(worker)

    def _on_trained(self, payload: object) -> None:
        cast(Report, payload)
        self._training = False
        self.refresh()

    def _on_failed(self, message: str) -> None:
        self.label_button.setEnabled(True)
        self._training = False
        self.refresh()
        self.status.setText(tr("ml.failed", error=message))

    # -- teaching examples ------------------------------------------------
    def label_examples(self) -> None:
        """Gather varied files in the background, then ask about them one by one."""
        self.label_button.setEnabled(False)
        worker = Worker(candidates, self.services.db)
        worker.signals.finished.connect(self._on_candidates)
        worker.signals.failed.connect(self._on_failed)
        QThreadPool.globalInstance().start(worker)

    def _on_candidates(self, payload: object) -> None:
        self.label_button.setEnabled(True)
        items = cast(list[Candidate], payload)
        if not items:
            self.status.setText(tr("label.nothing"))
            return
        dialog = LabelingDialog(self.services.db, items, self.window())
        dialog.exec()
        saved = dialog.saved
        dialog.deleteLater()
        self.refresh()
        if saved:
            self.status.setText(f"{tr('label.saved', count=saved)}\n{self.status.text()}")

    def retranslate(self) -> None:
        for label in self.findChildren(Label):
            if key := label.property("i18n"):
                label.setText(tr(str(key)))
        self.train_button.setText(tr("ml.train"))
        self.refresh()
