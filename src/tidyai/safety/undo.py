"""Reversible-action records.

Every optimizer action stores an :class:`UndoRecord`.  The record is pure data
(JSON-serialisable) so it can be persisted in SQLite and replayed after a
restart.  The actual revert functions are registered by the actions layer; the
safety layer only guarantees that a record is well-formed and that unknown or
failing undo handlers never crash the UI.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from loguru import logger
from pydantic import BaseModel, ConfigDict, Field, field_validator


class UndoKind(StrEnum):
    STARTUP_ENTRY = "startup_entry"
    POWER_PLAN = "power_plan"
    TWEAK = "tweak"
    CUSTOM = "custom"


class UndoRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: UndoKind
    target: str = Field(min_length=1, max_length=500)
    data: dict[str, Any] = Field(default_factory=dict)
    description: str = Field(default="", max_length=300)
    reversible: bool = True

    @field_validator("data")
    @classmethod
    def _json_serialisable(cls, value: dict[str, Any]) -> dict[str, Any]:
        try:
            json.dumps(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"undo data must be JSON-serialisable: {exc}") from exc
        return value

    @field_validator("target")
    @classmethod
    def _printable_target(cls, value: str) -> str:
        return "".join(ch for ch in value if ch.isprintable()) or "unknown"


@dataclass(frozen=True)
class UndoResult:
    ok: bool
    message: str

    @classmethod
    def success(cls, message: str = "reverted") -> UndoResult:
        return cls(True, message)

    @classmethod
    def failure(cls, message: str) -> UndoResult:
        return cls(False, message)


UndoHandler = Callable[[UndoRecord], UndoResult]


class UndoRegistry:
    def __init__(self) -> None:
        self._handlers: dict[UndoKind, UndoHandler] = {}

    def register(self, kind: UndoKind, handler: UndoHandler) -> None:
        self._handlers[kind] = handler

    def unregister(self, kind: UndoKind) -> None:
        self._handlers.pop(kind, None)

    def can_undo(self, kind: UndoKind) -> bool:
        return kind in self._handlers

    @property
    def kinds(self) -> tuple[UndoKind, ...]:
        return tuple(self._handlers)

    def revert(self, record: UndoRecord) -> UndoResult:
        if not record.reversible:
            return UndoResult.failure("This change is not reversible.")
        handler = self._handlers.get(record.kind)
        if handler is None:
            return UndoResult.failure(f"No undo handler for {record.kind}.")
        try:
            result = handler(record)
        except Exception as exc:  # pragma: no cover - handlers should not raise
            logger.exception("Undo handler failed for {}", record.kind)
            return UndoResult.failure(str(exc))
        return result
