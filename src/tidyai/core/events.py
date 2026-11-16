"""Framework-independent event bus used for progress reporting.

The scanner and action executors publish plain dataclasses; the UI bridges them
onto Qt signals in ``tidyai.ui.bridge``.  Keeping this module free of Qt means
the whole service layer is unit-testable without a QApplication.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any, TypeVar

from loguru import logger

PayloadT = TypeVar("PayloadT")


@dataclass(frozen=True)
class ScanProgress:
    stage: str = "scanning"
    category: str = ""
    done: int = 0
    total: int = 0
    message: str = ""

    @property
    def fraction(self) -> float:
        if self.total <= 0:
            return 0.0
        return min(1.0, self.done / self.total)


@dataclass(frozen=True)
class ScanFinished:
    scan_id: int
    total_bytes: int
    item_count: int
    cancelled: bool = False
    errors: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class CleanProgress:
    done: int = 0
    total: int = 0
    current: str = ""
    freed_bytes: int = 0


@dataclass(frozen=True)
class CleanFinished:
    freed_bytes: int
    deleted: int
    skipped: int
    errors: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class StatusMessage:
    level: str = "info"  # info | success | warning | error
    message: str = ""
    detail: str = ""


class EventBus:
    """A tiny synchronous pub/sub bus with typed topic names."""

    def __init__(self) -> None:
        self._handlers: dict[str, list[Callable[[Any], None]]] = {}

    def subscribe(self, topic: str, handler: Callable[[Any], None]) -> Callable[[], None]:
        self._handlers.setdefault(topic, []).append(handler)

        def unsubscribe() -> None:
            with suppress(ValueError):
                self._handlers.get(topic, []).remove(handler)

        return unsubscribe

    def publish(self, topic: str, payload: Any = None) -> None:
        for handler in list(self._handlers.get(topic, ())):
            try:
                handler(payload)
            except Exception:  # pragma: no cover - handlers must not break producers
                logger.exception("Event handler failed for topic {}", topic)

    def clear(self) -> None:
        self._handlers.clear()


TOPIC_PROGRESS = "scan.progress"
TOPIC_SCAN_DONE = "scan.finished"
TOPIC_CLEAN_PROGRESS = "clean.progress"
TOPIC_CLEAN_DONE = "clean.finished"
TOPIC_STATUS = "status"
TOPIC_NAVIGATE = "navigate"
