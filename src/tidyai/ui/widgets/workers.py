"""QRunnable helpers so slow work never blocks the UI thread."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from loguru import logger
from PySide6.QtCore import QCoreApplication, QObject, QRunnable, Signal, Slot


class WorkerSignals(QObject):
    finished = Signal(object)
    failed = Signal(str)
    progress = Signal(object)


class Worker(QRunnable):
    """Runs a callable on the global thread pool and emits its result."""

    def __init__(self, function: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
        super().__init__()
        self.function = function
        self.args = args
        self.kwargs = kwargs
        # Parent the signal source to the application so queued emissions are
        # never dropped when QThreadPool auto-deletes the runnable.
        self.signals = WorkerSignals(QCoreApplication.instance())
        self.setAutoDelete(True)

    @Slot()
    def run(self) -> None:
        try:
            result = self.function(*self.args, **self.kwargs)
        except Exception as exc:
            logger.exception("Background task failed")
            self.signals.failed.emit(str(exc))
            return
        self.signals.finished.emit(result)


class ProgressWorker(QRunnable):
    """Runs a callable that accepts a ``progress`` callback."""

    def __init__(self, function: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
        super().__init__()
        self.function = function
        self.args = args
        self.kwargs = kwargs
        # Parent the signal source to the application so queued emissions are
        # never dropped when QThreadPool auto-deletes the runnable.
        self.signals = WorkerSignals(QCoreApplication.instance())
        self.setAutoDelete(True)

    def _emit(self, payload: Any) -> None:
        self.signals.progress.emit(payload)

    @Slot()
    def run(self) -> None:
        try:
            result = self.function(*self.args, progress=self._emit, **self.kwargs)
        except Exception as exc:
            logger.exception("Background task failed")
            self.signals.failed.emit(str(exc))
            return
        self.signals.finished.emit(result)
