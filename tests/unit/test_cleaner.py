"""Cleaner tests: categories, scanner, service and page (no real deletion)."""

from __future__ import annotations

import shutil
import threading
from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

import tidyai.cleaner.scanner as scanner_module
import tidyai.ui.pages.cleaner as cleaner_ui
from tidyai.cleaner import (
    CleanCategory,
    CleanEnvironment,
    CleanerScanner,
    CleanerService,
    ScanResult,
)
from tidyai.cleaner.categories import build_categories
from tidyai.cleaner.scanner import measure_tree
from tidyai.core.container import Services
from tidyai.core.db import Database
from tidyai.safety import RestorePointResult, RiskLevel
from tidyai.ui.pages.cleaner import CleanerPage
from tidyai.ui.theme import apply_theme


@pytest.fixture
def environment(tmp_path: Path) -> CleanEnvironment:
    root = tmp_path / "FakeDrive"
    profile = root / "Users" / "tester"
    environment = CleanEnvironment(
        windows=root / "Windows",
        user_profile=profile,
        local_appdata=profile / "AppData" / "Local",
        roaming_appdata=profile / "AppData" / "Roaming",
        program_data=root / "ProgramData",
        program_files=(root / "Program Files", root / "Program Files (x86)"),
    )
    for directory in (
        environment.windows / "Temp",
        environment.local_appdata / "Temp",
        environment.local_appdata / "CrashDumps",
        environment.program_data / "Microsoft" / "Windows" / "WER" / "ReportQueue",
        environment.local_appdata / "Microsoft" / "Windows" / "Explorer",
        environment.local_appdata / "Google" / "Chrome" / "User Data" / "Default" / "Cache",
    ):
        directory.mkdir(parents=True, exist_ok=True)
    (environment.windows / "Temp" / "win.tmp").write_bytes(b"w" * 100)
    (environment.local_appdata / "Temp" / "user.tmp").write_bytes(b"u" * 300)
    (environment.local_appdata / "CrashDumps" / "app.dmp").write_bytes(b"d" * 500)
    (
        environment.program_data / "Microsoft" / "Windows" / "WER" / "ReportQueue" / "report.wer"
    ).write_text("wer", encoding="utf-8")
    explorer = environment.local_appdata / "Microsoft" / "Windows" / "Explorer"
    (explorer / "thumbcache_96.db").write_bytes(b"t" * 200)
    (
        environment.local_appdata
        / "Google"
        / "Chrome"
        / "User Data"
        / "Default"
        / "Cache"
        / "data_0"
    ).write_bytes(b"c" * 700)
    return environment


@pytest.fixture
def category(environment: CleanEnvironment) -> CleanCategory:
    return CleanCategory(
        id="temp",
        title_key="cleaner.category_temp",
        description_key="cleaner.category_temp_desc",
        glyph="◌",
        risk=RiskLevel.SAFE,
        roots=(
            environment.local_appdata / "Temp",
            environment.windows / "Temp",
        ),
        default_on=True,
    )


def test_scan_measures_roots_and_skips_reparse_points(
    environment: CleanEnvironment, category: CleanCategory
) -> None:
    scanner = CleanerScanner(environment, categories=[category])
    events: list[object] = []
    result = scanner.scan(progress=events.append)

    assert isinstance(result, ScanResult)
    assert not result.cancelled
    group = result.group("temp")
    assert group is not None
    assert group.has_items
    assert group.total_bytes == 400
    assert group.file_count == 2
    assert [item.path.name for item in group.items] == ["user.tmp", "win.tmp"]
    assert events


def test_scan_cancel_stops_early(environment: CleanEnvironment, category: CleanCategory) -> None:
    scanner = CleanerScanner(environment, categories=[category])
    cancel = threading.Event()
    cancel.set()
    result = scanner.scan(cancel=cancel)
    assert result.cancelled
    assert result.groups == ()


def test_scan_reports_unavailable_category(environment: CleanEnvironment) -> None:
    missing = CleanCategory(
        id="missing",
        title_key="cleaner.category_temp",
        description_key="cleaner.category_temp_desc",
        glyph="◌",
        risk=RiskLevel.SAFE,
        roots=(environment.local_appdata / "Nope",),
    )
    result = CleanerScanner(environment, categories=[missing]).scan()
    group = result.group("missing")
    assert group is not None
    assert not group.available
    assert not group.has_items


def test_scan_rejects_path_outside_allowlist(
    environment: CleanEnvironment, category: CleanCategory
) -> None:
    outside = environment.user_profile / "Documents"
    outside.mkdir(parents=True, exist_ok=True)
    (outside / "notes.txt").write_text("keep", encoding="utf-8")
    bad = CleanCategory(
        id="bad",
        title_key="cleaner.category_temp",
        description_key="cleaner.category_temp_desc",
        glyph="◌",
        risk=RiskLevel.SAFE,
        roots=(environment.user_profile,),
    )
    result = CleanerScanner(environment, categories=[bad]).scan()
    group = result.group("bad")
    assert group is not None
    assert group.errors
    assert not group.has_items


def test_file_category_expands_globs(
    environment: CleanEnvironment,
) -> None:
    explorer = environment.local_appdata / "Microsoft" / "Windows" / "Explorer"
    thumbnails = CleanCategory(
        id="thumbnails",
        title_key="cleaner.category_thumbnails",
        description_key="cleaner.category_thumbnails_desc",
        glyph="◌",
        risk=RiskLevel.SAFE,
        files=(explorer / "thumbcache_*.db",),
    )
    result = CleanerScanner(environment, categories=[thumbnails]).scan()
    group = result.group("thumbnails")
    assert group is not None
    assert group.item_count == 1
    assert group.total_bytes == 200


def test_service_dry_run_changes_nothing(
    environment: CleanEnvironment, category: CleanCategory, db: Database
) -> None:
    scanner = CleanerScanner(environment, categories=[category])
    trashed: list[str] = []
    service = CleanerService(
        db,
        scanner,
        trash=trashed.append,
        restore_point_factory=lambda: RestorePointResult(created=False, reason="admin_required"),
    )
    result = service.scan()
    report = service.clean(result, ["temp"], dry_run=True)
    assert report.dry_run
    assert report.deleted == 2
    assert report.freed_bytes == 400
    assert trashed == []
    assert (environment.local_appdata / "Temp" / "user.tmp").exists()


def test_service_moves_selected_items_to_trash(
    environment: CleanEnvironment, category: CleanCategory, db: Database
) -> None:
    scanner = CleanerScanner(environment, categories=[category])
    trashed: list[str] = []

    def fake_trash(path: str) -> None:
        trashed.append(path)
        target = Path(path)
        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink()

    service = CleanerService(
        db,
        scanner,
        trash=fake_trash,
        restore_point_factory=lambda: RestorePointResult(created=True, reason="ok"),
    )
    result = service.scan()
    report = service.clean(result, ["temp"])
    assert report.deleted == 2
    assert report.freed_bytes == 400
    assert len(trashed) == 2
    assert report.restore_point is not None and report.restore_point.created
    scans = db.list_scans(limit=1)
    assert scans and scans[0].freed_bytes == 400
    audit = db.list_audit(limit=10)
    assert any(row.action == "send2trash" for row in audit)

    remaining = service.scan()
    group = remaining.group("temp")
    assert group is not None and not group.has_items


def test_service_skips_path_that_became_protected(
    environment: CleanEnvironment, category: CleanCategory, db: Database
) -> None:
    scanner = CleanerScanner(environment, categories=[category])
    result = scanner.scan()
    item = result.group("temp").items[0]  # type: ignore[union-attr]
    item.path.unlink()
    trashed: list[str] = []
    service = CleanerService(
        db,
        scanner,
        trash=trashed.append,
        restore_point_factory=lambda: RestorePointResult(created=False, reason="admin_required"),
    )
    report = service.clean(result, ["temp"])
    assert report.skipped == 1
    assert report.deleted == 1
    assert report.errors


def test_service_permanent_delete_requires_configuration(
    environment: CleanEnvironment, category: CleanCategory, db: Database
) -> None:
    service = CleanerService(
        db,
        CleanerScanner(environment, categories=[category]),
        restore_point_factory=lambda: RestorePointResult(created=False, reason="admin_required"),
    )
    result = service.scan()
    with pytest.raises(ValueError):
        service.clean(result, ["temp"], permanent=True)


def test_service_permanent_delete_when_enabled(
    environment: CleanEnvironment, category: CleanCategory, db: Database
) -> None:
    service = CleanerService(
        db,
        CleanerScanner(environment, categories=[category]),
        allow_permanent=True,
        restore_point_factory=lambda: RestorePointResult(created=False, reason="admin_required"),
    )
    result = service.scan()
    report = service.clean(result, ["temp"], permanent=True)
    assert report.deleted == 2
    assert not (environment.local_appdata / "Temp" / "user.tmp").exists()


def test_service_cancel_before_first_item(
    environment: CleanEnvironment, category: CleanCategory, db: Database
) -> None:
    service = CleanerService(
        db,
        CleanerScanner(environment, categories=[category]),
        trash=lambda _path: None,
        restore_point_factory=lambda: RestorePointResult(created=False, reason="admin_required"),
    )
    result = service.scan()
    cancel = threading.Event()
    cancel.set()
    report = service.clean(result, ["temp"], cancel=cancel)
    assert report.cancelled
    assert report.deleted == 0


@pytest.mark.ui
def test_cleaner_page_scans_and_selects(
    qtbot: QtBot, services: Services, environment: CleanEnvironment, category: CleanCategory
) -> None:
    apply_theme(services.config)
    service = CleanerService(
        services.db,
        CleanerScanner(environment, categories=[category]),
        trash=lambda _path: None,
        restore_point_factory=lambda: RestorePointResult(created=False, reason="admin_required"),
    )
    services.cleaner = service
    page = CleanerPage(services)
    qtbot.addWidget(page)
    page.show()
    page.start_scan()

    qtbot.waitUntil(lambda: page._result is not None, timeout=5000)
    assert page._selection == {"temp"}
    assert page.selected_size.target > 0
    assert page.preview.topLevelItemCount() == 2
    assert page.clean_button.isEnabled()


def test_scanner_truncates_at_item_budget(
    environment: CleanEnvironment, category: CleanCategory
) -> None:
    scanner = CleanerScanner(environment, categories=[category], max_items_per_category=1)
    result = scanner.scan()
    group = result.group("temp")
    assert group is not None
    assert group.truncated
    assert group.item_count == 1


def test_scanner_reports_truncation_between_entries(environment: CleanEnvironment) -> None:
    root = environment.local_appdata / "Trunc"
    root.mkdir(parents=True, exist_ok=True)
    for index in range(3):
        (root / f"f{index}.bin").write_bytes(b"x" * (10 + index))
    limit = CleanCategory(
        id="trunc",
        title_key="cleaner.category_temp",
        description_key="cleaner.category_temp_desc",
        glyph="◌",
        risk=RiskLevel.SAFE,
        roots=(root,),
    )
    group = (
        CleanerScanner(environment, categories=[limit], max_items_per_category=2)
        .scan()
        .group("trunc")
    )
    assert group is not None
    assert group.truncated
    assert group.item_count == 2
    assert any("truncated" in error for error in group.errors)


def test_scanner_truncates_file_globs(
    environment: CleanEnvironment,
) -> None:
    explorer = environment.local_appdata / "Microsoft" / "Windows" / "Explorer"
    (explorer / "iconcache_16.db").write_bytes(b"i" * 10)
    thumbnails = CleanCategory(
        id="thumbnails",
        title_key="cleaner.category_thumbnails",
        description_key="cleaner.category_thumbnails_desc",
        glyph="◌",
        risk=RiskLevel.SAFE,
        files=(explorer / "*cache_*.db",),
    )
    scanner = CleanerScanner(environment, categories=[thumbnails], max_items_per_category=1)
    group = scanner.scan().group("thumbnails")
    assert group is not None
    assert group.truncated
    assert group.item_count == 1


def test_scanner_handles_unreadable_root(
    environment: CleanEnvironment,
    category: CleanCategory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_scandir = scanner_module.os.scandir

    def guarded_scandir(path: object) -> object:
        if str(path).endswith("Temp"):
            raise PermissionError("denied")
        return real_scandir(path)

    monkeypatch.setattr(scanner_module.os, "scandir", guarded_scandir)
    result = CleanerScanner(environment, categories=[category]).scan()
    group = result.group("temp")
    assert group is not None
    assert any("PermissionError" in error for error in group.errors)


def test_scanner_times_out(
    environment: CleanEnvironment,
    category: CleanCategory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ticks = iter([0.0, 0.0, 5.0, 5.0, 5.0, 5.0, 5.0, 5.0])
    monkeypatch.setattr(scanner_module.time, "monotonic", lambda: next(ticks))
    result = CleanerScanner(environment, categories=[category], timeout_per_category_s=1.0).scan()
    group = result.group("temp")
    assert group is not None
    assert group.errors


def test_scanner_accepts_single_file_root(
    environment: CleanEnvironment,
) -> None:
    target = environment.local_appdata / "CrashDumps" / "app.dmp"
    single = CleanCategory(
        id="crash",
        title_key="cleaner.category_crash",
        description_key="cleaner.category_crash_desc",
        glyph="◌",
        risk=RiskLevel.SAFE,
        roots=(target,),
    )
    group = CleanerScanner(environment, categories=[single]).scan().group("crash")
    assert group is not None
    assert group.item_count == 1
    assert group.total_bytes == 500


def test_scan_result_without_items(environment: CleanEnvironment, category: CleanCategory) -> None:
    result = CleanerScanner(environment, categories=[category]).scan()
    item = result.group("temp").items[0]  # type: ignore[union-attr]
    reduced = result.without_items({item.id})
    assert reduced.item_count == result.item_count - 1
    assert reduced.total_bytes < result.total_bytes
    assert reduced.scan_id == result.scan_id


def test_measure_tree_counts_nested_files(tmp_path: Path) -> None:
    root = tmp_path / "tree"
    (root / "nested").mkdir(parents=True)
    (root / "a.bin").write_bytes(b"a" * 10)
    (root / "nested" / "b.bin").write_bytes(b"b" * 20)
    size, files, newest = measure_tree(root)
    assert (size, files) == (30, 2)
    assert newest is not None


def test_measure_tree_respects_entry_budget(tmp_path: Path) -> None:
    root = tmp_path / "tree"
    root.mkdir()
    for index in range(5):
        (root / f"f{index}.bin").write_bytes(b"x")
    size, files, _ = measure_tree(root, max_entries=2)
    assert files <= 2
    assert size <= 2


def test_measure_tree_missing_file(tmp_path: Path) -> None:
    assert measure_tree(tmp_path / "missing.bin") == (0, 0, None)


def test_build_categories_finds_caches(environment: CleanEnvironment) -> None:
    categories = build_categories(environment)
    ids = {category.id for category in categories}
    assert {"temp", "browser", "app", "thumbnails", "crash", "wer", "prefetch"} <= ids
    temp = next(category for category in categories if category.id == "temp")
    assert environment.local_appdata / "Temp" in temp.roots
    assert temp.default_on
    prefetch = next(category for category in categories if category.id == "prefetch")
    assert prefetch.risk is RiskLevel.REVIEW
    filtered = build_categories(environment, enabled={"temp": False})
    assert "temp" not in {category.id for category in filtered}


def test_build_categories_detects_browser_and_app_cache(
    environment: CleanEnvironment,
) -> None:
    chrome_cache = (
        environment.local_appdata / "Google" / "Chrome" / "User Data" / "Default" / "Cache"
    )
    code_cache = environment.roaming_appdata / "Code" / "Cache"
    code_cache.mkdir(parents=True, exist_ok=True)
    categories = {category.id: category for category in build_categories(environment)}
    assert chrome_cache in categories["browser"].roots
    assert code_cache in categories["app"].roots


@pytest.mark.ui
def test_cleaner_page_dry_run_and_selection(
    qtbot: QtBot, services: Services, environment: CleanEnvironment, category: CleanCategory
) -> None:
    apply_theme(services.config)
    service = CleanerService(
        services.db,
        CleanerScanner(environment, categories=[category]),
        trash=lambda _path: None,
        restore_point_factory=lambda: RestorePointResult(created=False, reason="admin_required"),
    )
    services.cleaner = service
    page = CleanerPage(services)
    qtbot.addWidget(page)
    page.show()
    page.start_scan()
    qtbot.waitUntil(lambda: page._result is not None, timeout=5000)

    page.select_none()
    assert page._selection == set()
    assert not page.clean_button.isEnabled()

    page.select_safe()
    assert page._selection == {"temp"}
    page.dry_check.setChecked(True)
    page.clean_now()
    qtbot.waitUntil(lambda: not page._busy, timeout=5000)
    assert page._result is not None
    assert page._result.item_count == 2
    assert page.status_label.text() != ""


@pytest.mark.ui
def test_cleaner_page_cleans_selected_items(
    qtbot: QtBot,
    services: Services,
    environment: CleanEnvironment,
    category: CleanCategory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class AutoConfirm:
        def __init__(self, *args: object) -> None:
            pass

        def exec(self) -> bool:
            return True

    monkeypatch.setattr(cleaner_ui, "MessageBox", AutoConfirm)
    apply_theme(services.config)
    service = CleanerService(
        services.db,
        CleanerScanner(environment, categories=[category]),
        trash=lambda _path: None,
        restore_point_factory=lambda: RestorePointResult(created=True, reason="ok"),
    )
    services.cleaner = service
    page = CleanerPage(services)
    qtbot.addWidget(page)
    page.show()
    page.start_scan()
    qtbot.waitUntil(lambda: page._result is not None, timeout=5000)

    page.clean_now()
    qtbot.waitUntil(lambda: not page._busy, timeout=5000)
    assert page._result is not None
    assert page._result.item_count == 0
    assert page.preview.topLevelItemCount() == 0
    assert page.cards["temp"].checkbox.isChecked() is False


@pytest.mark.ui
def test_cleaner_page_reports_scan_failure(
    qtbot: QtBot, services: Services, environment: CleanEnvironment
) -> None:
    class BrokenScanner(CleanerScanner):
        def scan(self, **kwargs: object) -> ScanResult:  # type: ignore[override]
            raise RuntimeError("scanner exploded")

    apply_theme(services.config)
    services.cleaner = CleanerService(services.db, BrokenScanner(environment))
    page = CleanerPage(services)
    qtbot.addWidget(page)
    page.show()
    page.start_scan()
    qtbot.waitUntil(lambda: not page._busy, timeout=5000)
    assert page._result is None
    assert page.status_label.text() == ""


def test_scanner_governs_user_roots(environment: CleanEnvironment, category: CleanCategory) -> None:
    extra = environment.local_appdata / "ExtraCache"
    extra.mkdir(parents=True, exist_ok=True)
    (extra / "a.tmp").write_bytes(b"x" * 64)
    scanner = CleanerScanner(
        environment,
        categories=[category],
        user_roots=(extra, environment.windows),
    )
    assert scanner.rejected_user_roots
    assert str(environment.windows) in {root for root, _reason in scanner.rejected_user_roots}
    assert scanner.policy.check_delete(extra / "a.tmp").allowed


def test_service_scan_failure_is_persisted(db: Database) -> None:
    class BrokenScanner(CleanerScanner):
        def scan(self, **kwargs: object) -> ScanResult:  # type: ignore[override]
            raise RuntimeError("boom")

    service = CleanerService(db, BrokenScanner(CleanEnvironment.defaults()))
    with pytest.raises(RuntimeError):
        service.scan()
    scans = db.list_scans(limit=1)
    assert scans and scans[0].status == "failed"


def test_service_trash_failure_is_skipped(
    environment: CleanEnvironment, category: CleanCategory, db: Database
) -> None:
    def failing_trash(_path: str) -> None:
        raise PermissionError("locked")

    service = CleanerService(
        db,
        CleanerScanner(environment, categories=[category]),
        trash=failing_trash,
        restore_point_factory=lambda: RestorePointResult(created=False, reason="admin_required"),
    )
    report = service.clean(service.scan(), ["temp"])
    assert report.deleted == 0
    assert report.skipped == 2
    assert len(report.errors) == 2
    audit = db.list_audit(limit=5)
    assert any(row.action == "cleanup" and row.result == "failed" for row in audit)


def test_service_restore_point_factory_failure_is_reported(
    environment: CleanEnvironment, category: CleanCategory, db: Database
) -> None:
    def broken_factory() -> RestorePointResult:
        raise RuntimeError("no restore")

    service = CleanerService(
        db,
        CleanerScanner(environment, categories=[category]),
        trash=lambda _path: None,
        restore_point_factory=broken_factory,
    )
    report = service.clean(service.scan(), ["temp"])
    assert report.restore_point is not None
    assert report.restore_point.created is False
    assert report.restore_point.reason == "runner_failed"


def test_service_reports_progress(
    environment: CleanEnvironment, category: CleanCategory, db: Database
) -> None:
    events: list[str] = []
    service = CleanerService(
        db,
        CleanerScanner(environment, categories=[category]),
        trash=lambda _path: None,
        restore_point_factory=lambda: RestorePointResult(created=False, reason="admin_required"),
    )
    report = service.clean(
        service.scan(), ["temp"], dry_run=True, progress=lambda event: events.append(event.current)
    )
    assert report.deleted == 2
    assert len(events) >= 3


def test_scan_survives_access_denied_root(
    environment: CleanEnvironment, category: CleanCategory, monkeypatch: pytest.MonkeyPatch
) -> None:
    locked = category.roots[0]
    real_exists = Path.exists

    def exists(self: Path, **kwargs: bool) -> bool:
        if self == locked:
            raise PermissionError("denied")
        return real_exists(self, **kwargs)

    scanner = CleanerScanner(environment, categories=[category])
    monkeypatch.setattr(Path, "exists", exists)
    group = scanner.scan().group("temp")
    assert group is not None
    assert group.available
    assert group.item_count
