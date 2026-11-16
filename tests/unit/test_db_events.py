from __future__ import annotations

from pathlib import Path

from tidyai.core.db import Database
from tidyai.core.events import EventBus, ScanProgress


def test_scan_lifecycle(db: Database) -> None:
    scan_id = db.start_scan("scan")
    db.add_scan_items(
        scan_id,
        [
            {
                "id": "c_1",
                "category": "temp",
                "path": r"C:\Temp\a.tmp",
                "size_bytes": 100,
                "file_count": 2,
                "risk": "safe",
                "selected": True,
            }
        ],
    )
    db.finish_scan(scan_id, status="complete", total_size_bytes=100, item_count=1)

    scans = db.list_scans()
    assert len(scans) == 1
    assert scans[0].id == scan_id
    assert scans[0].item_count == 1
    assert scans[0].freed_bytes == 0
    assert db.get_scan(scan_id) is not None
    assert db.get_scan(9999) is None


def test_audit_and_actions(db: Database) -> None:
    db.add_audit("clean", "recycle", r"C:\Temp\a.tmp", "ok", detail="1 KB")
    audit = db.list_audit()
    assert audit[0].action == "recycle"
    assert audit[0].result == "ok"

    action_id = db.add_action(
        "startup",
        "s_1",
        payload={"name": "Updater"},
        undo={"type": "enable_startup", "hive": "HKCU"},
    )
    actions = db.list_actions()
    assert actions[0].undoable is True
    assert actions[0].undo["type"] == "enable_startup"
    db.mark_action_undone(action_id)
    assert db.list_actions()[0].status == "undone"
    db.mark_action_status(action_id, "failed")
    assert db.list_actions()[0].status == "failed"


def test_ai_telemetry_never_stores_content(db: Database) -> None:
    db.add_ai_request(
        provider="mock",
        model="rules-v1",
        request_hash="a" * 64,
        prompt_tokens=12,
        completion_tokens=8,
        latency_ms=42,
        ok=True,
    )
    rows = db.query("SELECT * FROM ai_requests")
    assert rows[0]["request_hash"] == "a" * 64
    columns = set(rows[0].keys())
    assert "payload" not in columns
    assert "prompt" not in columns


def test_report_records(db: Database, tmp_path: Path) -> None:
    db.add_report("markdown", str(tmp_path / "report.md"), {"scan": 1})
    rows = db.query("SELECT * FROM reports")
    assert rows[0]["kind"] == "markdown"


def test_event_bus() -> None:
    bus = EventBus()
    received: list[ScanProgress] = []
    unsubscribe = bus.subscribe("scan.progress", received.append)
    bus.publish("scan.progress", ScanProgress(category="temp", done=1, total=2))
    assert received[0].fraction == 0.5
    unsubscribe()
    bus.publish("scan.progress", ScanProgress(done=2, total=2))
    assert len(received) == 1


def test_event_bus_handler_errors_are_contained() -> None:
    bus = EventBus()
    bus.subscribe("x", lambda _: (_ for _ in ()).throw(RuntimeError("boom")))
    bus.publish("x", None)  # must not raise
