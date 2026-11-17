"""Undo records and the handler registry."""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from tidyai.safety import UndoKind, UndoRecord, UndoRegistry, UndoResult


def test_undo_record_is_json_serialisable() -> None:
    record = UndoRecord(
        kind=UndoKind.STARTUP_ENTRY,
        target="steam",
        data={"hkey": "HKCU", "value": "Steam"},
        description="Re-enable Steam at login",
    )
    payload = record.model_dump(mode="json")
    assert json.loads(json.dumps(payload))["target"] == "steam"
    assert record.reversible is True


def test_undo_record_rejects_non_serialisable_data() -> None:
    with pytest.raises(ValidationError):
        UndoRecord(kind=UndoKind.CUSTOM, target="x", data={"when": object()})


def test_undo_record_requires_a_target() -> None:
    with pytest.raises(ValidationError):
        UndoRecord(kind=UndoKind.CUSTOM, target="")


def test_undo_record_rejects_extra_fields() -> None:
    with pytest.raises(ValidationError):
        UndoRecord(kind=UndoKind.CUSTOM, target="x", handler="evil")  # type: ignore[call-arg]


def test_undo_record_sanitises_the_target() -> None:
    record = UndoRecord(kind=UndoKind.CUSTOM, target="a\x00b\x07c")
    assert record.target == "abc"
    assert UndoRecord(kind=UndoKind.CUSTOM, target="\x00\x07").target == "unknown"


def test_undo_result_helpers() -> None:
    ok = UndoResult.success()
    assert ok.ok is True
    assert ok.message == "reverted"
    failure = UndoResult.failure("nope")
    assert failure.ok is False
    assert failure.message == "nope"


def test_registry_tracks_handlers() -> None:
    registry = UndoRegistry()
    assert registry.kinds == ()
    assert registry.can_undo(UndoKind.POWER_PLAN) is False

    registry.register(UndoKind.POWER_PLAN, lambda _record: UndoResult.success("restored"))
    assert registry.can_undo(UndoKind.POWER_PLAN) is True
    assert registry.kinds == (UndoKind.POWER_PLAN,)

    record = UndoRecord(kind=UndoKind.POWER_PLAN, target="balanced")
    assert registry.revert(record) == UndoResult.success("restored")

    registry.unregister(UndoKind.POWER_PLAN)
    assert registry.can_undo(UndoKind.POWER_PLAN) is False
    assert registry.revert(record).ok is False

    registry.unregister(UndoKind.POWER_PLAN)  # idempotent


def test_revert_fails_for_irreversible_records() -> None:
    registry = UndoRegistry()
    registry.register(UndoKind.CUSTOM, lambda _record: UndoResult.success())
    record = UndoRecord(kind=UndoKind.CUSTOM, target="x", reversible=False)
    result = registry.revert(record)
    assert result.ok is False
    assert "not reversible" in result.message


def test_revert_survives_a_failing_handler() -> None:
    registry = UndoRegistry()

    def explode(record: UndoRecord) -> UndoResult:
        raise RuntimeError("boom")

    registry.register(UndoKind.CUSTOM, explode)
    result = registry.revert(UndoRecord(kind=UndoKind.CUSTOM, target="x"))
    assert result.ok is False
    assert result.message == "boom"
