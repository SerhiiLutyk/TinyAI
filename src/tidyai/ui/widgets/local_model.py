"""Settings card for the local model: status, recommendation and download."""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import cast

from PySide6.QtCore import QThreadPool, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QHBoxLayout, QWidget
from qfluentwidgets import FluentIcon, MessageBox, PrimaryPushButton, ProgressBar, PushButton

from tidyai.ai.local import (
    DEFAULT_URL,
    DOWNLOAD_PAGE,
    LocalStatus,
    ModelChoice,
    OllamaServer,
    PullProgress,
    recommend_model,
)
from tidyai.core.container import Services
from tidyai.core.i18n import tr
from tidyai.ui.theme import SPACE_S
from tidyai.ui.widgets.cards import Card, Label, translated
from tidyai.ui.widgets.workers import ProgressWorker, Worker


class LocalModelCard(Card):
    """Everything needed to set up a model that runs on this PC."""

    #: Emitted when the user picks a model to use.
    model_chosen = Signal(str)

    def __init__(self, services: Services, parent: QWidget | None = None) -> None:
        super().__init__(parent, padding=16, name="inset")
        self.services = services
        self._status: LocalStatus | None = None
        self._choice: ModelChoice | None = None
        self._busy = False
        self._cancel = threading.Event()

        self.content.addWidget(Label("local.title", "strong"))
        self.content.addWidget(Label("local.hint", "caption", wrap=True))
        self.status_label = Label(role="body", wrap=True)
        self.content.addWidget(self.status_label)
        self.recommend_label = Label(role="caption", wrap=True)
        self.content.addWidget(self.recommend_label)
        self.progress = ProgressBar()
        self.progress.setVisible(False)
        self.content.addWidget(self.progress)

        row = QHBoxLayout()
        row.setSpacing(SPACE_S)
        self.check_button = translated(PushButton(FluentIcon.SYNC, ""), "local.check")
        self.check_button.clicked.connect(self.refresh)
        self.install_button = translated(PushButton(FluentIcon.LINK, ""), "local.install")
        self.install_button.clicked.connect(self.open_download_page)
        self.download_button = translated(
            PrimaryPushButton(FluentIcon.DOWNLOAD, ""), "local.download"
        )
        self.download_button.clicked.connect(self.download)
        self.use_button = translated(PushButton(FluentIcon.ACCEPT, ""), "local.use")
        self.use_button.clicked.connect(self.use_recommended)
        self.cancel_button = translated(PushButton(FluentIcon.CLOSE, ""), "common.cancel")
        self.cancel_button.clicked.connect(self.cancel)
        for button in (
            self.check_button,
            self.install_button,
            self.download_button,
            self.use_button,
            self.cancel_button,
        ):
            row.addWidget(button)
        row.addStretch(1)
        self.content.addLayout(row)
        self._render()

    # -- state ------------------------------------------------------------
    def server(self) -> OllamaServer:
        if self.services.local_server is not None:
            return cast(OllamaServer, self.services.local_server)
        llm = self.services.config.llm
        url = llm.base_url if llm.provider == "ollama" and llm.base_url else DEFAULT_URL
        return OllamaServer(url)

    def _recommend(self) -> ModelChoice:
        snapshot = self.services.get_collector().collect_static()
        # Integrated graphics report little or no dedicated memory.
        vram = max((gpu.vram_mb for gpu in snapshot.gpus), default=0)
        return recommend_model(snapshot.memory.total_bytes, vram)

    def refresh(self) -> None:
        if self._busy:
            return
        self._set_busy(True)
        self.status_label.setText(tr("local.checking"))

        def probe() -> tuple[LocalStatus, ModelChoice]:
            try:
                choice = self._recommend()
            except Exception:
                choice = recommend_model(0)  # the smallest model always fits
            return self.server().status(), choice

        worker = Worker(probe)
        worker.signals.finished.connect(self._on_status)
        worker.signals.failed.connect(self._on_failed)
        QThreadPool.globalInstance().start(worker)

    def _on_status(self, payload: object) -> None:
        self._status, self._choice = cast(tuple[LocalStatus, ModelChoice], payload)
        self._set_busy(False)

    def _on_failed(self, message: str) -> None:
        self._set_busy(False)
        self.status_label.setText(tr("local.failed", error=message))

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self._render()

    def _render(self) -> None:
        status, choice = self._status, self._choice
        if status is None:
            text = tr("local.unknown")
        elif not status.running:
            text = tr("local.not_running")
        elif status.models:
            text = tr("local.running", models=", ".join(status.models))
        else:
            text = tr("local.no_models")
        self.status_label.setText(text)
        installed = bool(status and choice and status.has(choice.name))
        if choice is not None:
            self.recommend_label.setText(
                tr(
                    f"local.recommend_{choice.runs_on}",
                    model=choice.name,
                    size=choice.download_gb,
                )
            )
        running = bool(status and status.running)
        self.check_button.setEnabled(not self._busy)
        self.install_button.setVisible(not running)
        self.download_button.setVisible(running and choice is not None and not installed)
        self.download_button.setEnabled(not self._busy)
        self.use_button.setVisible(installed)
        self.cancel_button.setVisible(self._busy and self.progress.isVisibleTo(self))

    # -- actions ----------------------------------------------------------
    def open_download_page(self) -> None:
        QDesktopServices.openUrl(QUrl(DOWNLOAD_PAGE))

    def use_recommended(self) -> None:
        if self._choice is not None:
            self.model_chosen.emit(self._choice.name)

    def download(self) -> None:
        choice = self._choice
        if choice is None or self._busy:
            return
        body = tr("local.confirm_body", model=choice.name, size=choice.download_gb)
        if not MessageBox(tr("local.download"), body, self.window()).exec():
            return
        self._cancel = threading.Event()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setVisible(True)
        self._set_busy(True)
        self.status_label.setText(tr("local.downloading", model=choice.name))
        server, cancel = self.server(), self._cancel

        def run(progress: Callable[[PullProgress], None]) -> str:
            done = server.pull(choice.name, progress=progress, should_stop=cancel.is_set)
            return choice.name if done else ""

        worker = ProgressWorker(run)
        worker.signals.progress.connect(self._on_progress)
        worker.signals.finished.connect(self._on_downloaded)
        worker.signals.failed.connect(self._on_download_failed)
        QThreadPool.globalInstance().start(worker)

    def cancel(self) -> None:
        self._cancel.set()

    def _on_progress(self, payload: object) -> None:
        if isinstance(payload, PullProgress) and payload.total > 0:
            self.progress.setValue(int(100 * payload.completed / payload.total))

    def _on_downloaded(self, model: object) -> None:
        self.progress.setVisible(False)
        self._set_busy(False)
        if model:
            self.model_chosen.emit(str(model))
            self.refresh()

    def _on_download_failed(self, message: str) -> None:
        self.progress.setVisible(False)
        self._on_failed(message)

    def retranslate(self) -> None:
        self._render()
