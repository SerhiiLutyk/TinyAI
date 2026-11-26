"""Watches memory in the background and cleans it on request or automatically.

It belongs to the main window, so automatic cleaning and the tray icon work
whichever page is open, and while the window is hidden.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import cast

from PySide6.QtCore import QObject, QThreadPool, QTimer, Signal

from tidyai.core.container import Services
from tidyai.safety import is_admin
from tidyai.system.memory import MemoryResult, MemoryStats, clean_memory, read_memory
from tidyai.ui.widgets.workers import Worker

INTERVAL_MS = 2000
#: Pause after an automatic cleanup, so a full machine is not cleaned in a loop.
THRESHOLD_COOLDOWN_S = 300.0


class MemoryMonitor(QObject):
    updated = Signal(object)
    #: ``(MemoryResult, automatic)``
    cleaned = Signal(object, bool)
    failed = Signal(str)

    def __init__(
        self,
        services: Services,
        parent: QObject | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__(parent)
        self.services = services
        self._clock = clock
        self._reader = services.memory_reader or read_memory
        self.elevated = bool((services.admin_checker or is_admin)())
        self.stats = MemoryStats()
        self.busy = False
        self.last_result: MemoryResult | None = None
        #: Start of the periodic countdown, and of the cooldown after a cleanup.
        self._period_start = clock()
        self._last_clean: float | None = None
        self._automatic = False
        self.timer = QTimer(self)
        self.timer.setInterval(INTERVAL_MS)
        self.timer.timeout.connect(self.tick)

    def start(self) -> None:
        self.tick()
        self.timer.start()

    def tick(self) -> None:
        self.stats = self._reader()
        self.updated.emit(self.stats)
        if self.due():
            self.clean(automatic=True)

    def due(self) -> bool:
        """Is an automatic cleanup wanted right now?"""
        if self.busy:
            return False
        config = self.services.config.memory
        now = self._clock()
        if config.auto_interval and now - self._period_start >= config.interval_minutes * 60:
            return True
        if not config.auto_threshold or self.stats.percent < config.threshold_percent:
            return False
        return self._last_clean is None or now - self._last_clean >= THRESHOLD_COOLDOWN_S

    def clean(self, *, automatic: bool = False) -> None:
        if self.busy:
            return
        self.busy = True
        self._automatic = automatic
        self._period_start = self._last_clean = self._clock()
        regions = tuple(self.services.config.memory.regions)
        cleaner = self.services.memory_cleaner or clean_memory
        elevated = self.elevated

        def run() -> MemoryResult:
            return cast(MemoryResult, cleaner(regions, elevated=elevated))

        worker = Worker(run)
        # Bound methods: delivery stops cleanly if the monitor is destroyed.
        worker.signals.finished.connect(self._finished)
        worker.signals.failed.connect(self._failed)
        QThreadPool.globalInstance().start(worker)

    def _finished(self, payload: object) -> None:
        result = cast(MemoryResult, payload)
        automatic = self._automatic
        self.busy = False
        self.last_result = result
        self.stats = result.after
        self.services.db.add_audit(
            "memory",
            "clean_memory",
            ",".join(result.done) or "-",
            "ok" if result.done else "skipped",
            detail=f"freed {result.freed} bytes",
            actor="auto" if automatic else "user",
        )
        self.updated.emit(self.stats)
        self.cleaned.emit(result, automatic)

    def _failed(self, message: str) -> None:
        self.busy = False
        self.failed.emit(message)
