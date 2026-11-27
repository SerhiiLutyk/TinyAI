"""Disk analyzer, Recycle Bin guard, elevation and the Groq provider."""

from __future__ import annotations

import gc
import json
import stat
import threading
from pathlib import Path
from typing import Any

import httpx
import pytest
from PySide6.QtCore import Qt
from pytestqt.qtbot import QtBot

import tidyai.ui.pages.analyzer as analyzer_ui
import tidyai.ui.widgets.admin as admin_ui
from tidyai.ai import AiAdvisor, Completion, GroqProvider, MockProvider, create_provider
from tidyai.ai.local import schema_for
from tidyai.ai.models import Advice, Verdict
from tidyai.ai.plan import build_explain_prompt
from tidyai.ai.prompt import Prompt
from tidyai.analyzer import AnalyzerService, Rect, describe, drive, knowledge, scan_tree, squarify
from tidyai.analyzer.insight import Finding, biggest, investigate, known_safe
from tidyai.analyzer.scan import _collector_paused, remove_node
from tidyai.analyzer.service import remove_forever
from tidyai.app import acquire_instance
from tidyai.core.config import LLMConfig, PrivacyConfig
from tidyai.core.container import Services
from tidyai.core.db import Database
from tidyai.core.elevation import RESTART_FLAG, relaunch_as_admin, relaunch_command
from tidyai.core.recyclebin import (
    BIN_DISABLED,
    TOO_BIG,
    BinSettings,
    recycle_block_reason,
    windows_settings,
)
from tidyai.safety import RiskLevel, SafetyPolicy, SystemPaths
from tidyai.ui.main_window import MainWindow
from tidyai.ui.widgets.insight_panel import candidates_for, merge, outer_size


@pytest.fixture
def home(tmp_path: Path) -> Path:
    profile = tmp_path / "Drive" / "Users" / "tester"
    files = {
        "Downloads/old/setup.exe": 9000,
        "Downloads/old/movie.mp4": 5000,
        "Downloads/archive.zip": 3000,
        "Documents/thesis.docx": 700,
        "AppData/Local/Temp/junk/a.tmp": 400,
    }
    for name, size in files.items():
        path = profile / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
    return profile


def service(db: Database, home: Path, trashed: list[str], **kwargs: Any) -> AnalyzerService:
    drive = home.parent.parent
    system = SystemPaths(
        windows_dir=drive / "Windows",
        program_files=(drive / "Program Files",),
        program_data=drive / "ProgramData",
        user_profile=home,
    )
    kwargs.setdefault("recycle_guard", lambda _path, _size: None)
    return AnalyzerService(
        db,
        policy_factory=lambda: SafetyPolicy(system=system),
        trash=trashed.append,
        **kwargs,
    )


def node(scan: Any, *names: str) -> Any:
    current = scan.root
    for name in names:
        current = next(child for child in current.children if child.name == name)
    return current


# -- scanning and layout --------------------------------------------------
def test_scan_sizes_extensions_and_removal(home: Path) -> None:
    seen: list[object] = []
    scan = scan_tree(home, progress=seen.append)
    assert scan.root.size == 18100
    assert scan.root.files == 5
    assert next(child.name for child in scan.root.children) == "Downloads"
    assert scan.largest[0].name == "setup.exe"
    assert scan.extensions[0][0] == ".exe"
    old = node(scan, "Downloads", "old")
    assert old.size == 14000 and old.share() > 0.8
    remove_node(old)
    assert scan.root.size == 4100
    assert scan.root.files == 3
    remove_node(scan.root)  # the root itself cannot be removed
    assert scan.root.size == 4100


def test_scan_keeps_only_large_files_listed(tmp_path: Path) -> None:
    tmp_path = tmp_path / "flat"
    tmp_path.mkdir()
    for index in range(10):
        (tmp_path / f"{index}.bin").write_bytes(b"x" * (index + 1))
    scan = scan_tree(tmp_path, files_per_folder=3)
    assert [child.size for child in scan.root.children] == [10, 9, 8]
    assert scan.root.other_files == 7
    assert scan.root.other_size == 28
    assert scan.root.size == 55


def test_scan_cancel_and_missing_root(tmp_path: Path) -> None:
    cancel = threading.Event()
    cancel.set()
    assert scan_tree(tmp_path, cancel=cancel).cancelled
    assert scan_tree(tmp_path / "missing").denied == 1


def test_treemap_fills_the_area_proportionally() -> None:
    rects = squarify([6, 6, 4, 3, 2, 2, 1, 0], Rect(0, 0, 600, 400))
    assert sum(rect.area for rect in rects) == pytest.approx(240000)
    assert rects[0].area == pytest.approx(240000 * 6 / 24)
    assert rects[-1].area == 0
    for rect in rects:
        assert rect.x >= -1e-6 and rect.x + rect.w <= 600.001
        assert rect.y >= -1e-6 and rect.y + rect.h <= 400.001
    assert squarify([], Rect(0, 0, 1, 1)) == []
    assert squarify([1], Rect(0, 0, 0, 5))[0].area == 0


@pytest.mark.parametrize("threads", [1, 2, 8])
def test_threaded_scan_counts_everything_once(tmp_path: Path, threads: int) -> None:
    root = tmp_path / "wide"
    for outer in range(12):
        for inner in range(6):
            folder = root / f"d{outer}" / f"e{inner}"
            folder.mkdir(parents=True)
            (folder / "f.log").write_bytes(b"x" * (outer + 1))
    scan = scan_tree(root, threads=threads)
    assert scan.root.files == 72
    assert scan.root.size == 6 * sum(range(1, 13))
    assert scan.extensions == ((".log", scan.root.size, 72),)
    assert [child.name for child in scan.root.children][:2] == ["d11", "d10"]
    assert scan.largest[0].size == 12
    assert scan.largest[0].path.is_file()
    assert not scan.cancelled


@pytest.mark.parametrize(("penalty", "wanted"), [(False, 4), (True, 2), (None, 4)])
def test_thread_count_follows_the_drive(
    monkeypatch: pytest.MonkeyPatch, penalty: bool | None, wanted: int
) -> None:
    monkeypatch.setattr(drive, "seek_penalty", lambda _path: penalty)
    monkeypatch.setattr(drive.os, "cpu_count", lambda: 12)
    assert drive.threads_for(Path("C:/")) == wanted


def test_seek_penalty_never_raises(tmp_path: Path) -> None:
    assert drive.seek_penalty(Path(tmp_path.anchor)) in (True, False, None)
    assert drive.seek_penalty(Path("relative")) is None


# -- knowledge -------------------------------------------------------------
@pytest.mark.parametrize(
    ("path", "is_dir", "kind", "risk"),
    [
        (r"C:\pagefile.sys", False, "pagefile", "keep"),
        (r"C:\Windows", True, "windows", "keep"),
        (r"C:\Windows\System32\a.dll", False, "windows", "keep"),
        (r"C:\Windows\Temp\x.etl", False, "temp", "safe"),
        (r"C:\Program Files\App\app.exe", False, "programs", "keep"),
        (r"C:\Users\a\AppData\Local\App\Cache\f_001", False, "cache", "safe"),
        (r"C:\Users\a\AppData\Local\Temp\folder", True, "temp", "safe"),
        (r"C:\Users\a\Downloads\setup.exe", False, "program", "review"),
        (r"C:\Users\a\Downloads\disk.vhdx", False, "virtual_disk", "keep"),
        (r"C:\project\node_modules\x\i.js", False, "node_modules", "review"),
        (r"C:\project\.git\objects\ab", False, "git", "keep"),
        (r"C:\Temp\cache\passwords.kdbx", False, "secret", "keep"),
        (r"D:\something.xyz", False, "unknown", "review"),
        (r"D:\temp\report.docx", False, "document", "keep"),
        (r"D:\temp", True, "folder", "review"),
        (r"D:\cache-service\main.py", False, "unknown", "review"),
        (r"C:\Users\a\Documents\old\x.tmp", False, "personal", "keep"),
        (r"D:\Games", True, "folder", "review"),
        (r"D:\$Recycle.Bin\x\file", False, "recycle", "review"),
    ],
)
def test_describe(path: str, is_dir: bool, kind: str, risk: str) -> None:
    info = describe(Path(path), is_dir=is_dir)
    assert (info.kind, info.risk.value) == (kind, risk)
    assert info.text("uk") and info.text("en")


# -- removal ---------------------------------------------------------------
def test_recycle_only_what_the_rules_allow(db: Database, home: Path) -> None:
    trashed: list[str] = []
    analyzer = service(db, home, trashed)
    scan = scan_tree(home)
    archive = node(scan, "Downloads", "archive.zip")
    assert analyzer.recycle(archive).allowed
    assert trashed == [str(archive.path)]
    assert analyzer.recycle(node(scan, "AppData", "Local", "Temp", "junk")).allowed

    for names in (("Documents", "thesis.docx"), ("Documents",), ("AppData",), ("Downloads",)):
        check = analyzer.recycle(node(scan, *names))
        assert not check.allowed, names
    assert len(trashed) == 2
    assert any(row.result == "blocked" for row in db.list_audit())


def test_a_program_folder_in_roaming_can_be_recycled(db: Database, home: Path) -> None:
    folder = home / "AppData" / "Roaming" / "some-launcher"
    folder.mkdir(parents=True)
    (folder / "data.bin").write_bytes(b"x" * 10)
    trashed: list[str] = []
    analyzer = service(db, home, trashed)
    scan = scan_tree(home)
    assert not analyzer.check_delete(node(scan, "AppData", "Roaming")).allowed
    assert analyzer.recycle(node(scan, "AppData", "Roaming", "some-launcher")).allowed
    assert trashed == [str(folder)]


def test_permanent_delete(db: Database, home: Path) -> None:
    project = home / "Downloads" / "old" / "project"
    (project / ".git").mkdir(parents=True)
    locked = project / ".git" / "object"
    locked.write_bytes(b"x")
    locked.chmod(stat.S_IREAD)
    copy = project / "Chrome" / "User Data" / "Default"
    copy.mkdir(parents=True)
    (copy / "Login Data").write_bytes(b"x")
    analyzer = service(db, home, [], recycle_guard=lambda _p, _s: TOO_BIG)
    scan = scan_tree(home)
    target = node(scan, "Downloads", "old", "project")
    assert analyzer.check_delete(target).reason == TOO_BIG
    check = analyzer.check_delete(target, permanent=True)
    assert check.allowed and set(check.warnings) == {"browser_profile", "vcs_metadata"}
    assert analyzer.delete_permanently(target).allowed
    assert not project.exists()
    assert db.list_audit()[0].action == "delete_permanently"
    # Gone now: the repeated check refuses.
    assert not analyzer.delete_permanently(target).allowed


def test_live_browser_profiles_and_keys_stay(db: Database, home: Path) -> None:
    live = home / "AppData" / "Local" / "Browser" / "User Data"
    live.mkdir(parents=True)
    (live / "Login Data").write_bytes(b"x")
    keys = home / "Downloads" / "old" / "keys" / ".ssh"
    keys.mkdir(parents=True)
    analyzer = service(db, home, [])
    scan = scan_tree(home)
    for names, reason in (
        (("AppData", "Local", "Browser"), "browser_profile"),
        (("Downloads", "old", "keys"), "credentials"),
    ):
        assert not analyzer.check_delete(node(scan, *names)).allowed
        check = analyzer.delete_permanently(node(scan, *names))
        assert check.reason == reason, names
    assert live.exists() and keys.exists()


def test_failed_permanent_delete(db: Database, home: Path) -> None:
    def busy(_path: Path) -> None:
        raise PermissionError("busy")

    analyzer = service(db, home, [], remover=busy)
    scan = scan_tree(home)
    assert analyzer.delete_permanently(node(scan, "Downloads", "old")).reason == "partly_deleted"
    assert analyzer.delete_permanently(node(scan, "Downloads", "archive.zip")).reason == "in_use"


def test_remove_forever_handles_read_only_files(tmp_path: Path) -> None:
    single = tmp_path / "one"
    single.write_text("x")
    single.chmod(stat.S_IREAD)
    remove_forever(single)
    assert not single.exists()


def test_recycle_guard_and_failures(db: Database, home: Path) -> None:
    scan = scan_tree(home)
    archive = node(scan, "Downloads", "archive.zip")
    guarded = service(db, home, [], recycle_guard=lambda _p, _s: TOO_BIG)
    assert guarded.recycle(archive).reason == TOO_BIG

    def locked(_path: str) -> None:
        raise PermissionError("locked")

    failing = service(db, home, [])
    failing._trash = locked
    assert failing.recycle(archive).reason == "in_use"
    archive.path.unlink()
    assert not service(db, home, []).check_delete(archive).allowed


def test_protected_content_blocks_a_folder(db: Database, home: Path) -> None:
    (home / "Downloads" / "old" / ".git").mkdir()
    scan = scan_tree(home)
    check = service(db, home, []).check_delete(node(scan, "Downloads", "old"))
    # Allowed only together with a warning the user has to read.
    assert check.allowed and check.warnings == ("vcs_metadata",)
    (home / "Downloads" / "old" / ".aws").mkdir()
    check = service(db, home, []).check_delete(node(scan_tree(home), "Downloads", "old"))
    assert check.reason == "credentials"


def test_recycle_bin_limits() -> None:
    def reader(settings: BinSettings) -> Any:
        return lambda _path: settings

    path = Path(r"C:\x")
    assert recycle_block_reason(path, 10, reader(BinSettings())) is None
    assert recycle_block_reason(path, 10, reader(BinSettings(max_bytes=11))) is None
    assert recycle_block_reason(path, 10, reader(BinSettings(max_bytes=10))) == TOO_BIG
    assert recycle_block_reason(path, 1, reader(BinSettings(disabled=True))) == BIN_DISABLED

    def broken(_path: Path) -> BinSettings:
        raise OSError

    assert recycle_block_reason(path, 1, broken) is None
    assert isinstance(windows_settings(Path.home()), BinSettings)


# -- assistant ---------------------------------------------------------------
def advisor(db: Database, provider: Any = None) -> AiAdvisor:
    return AiAdvisor(db, provider or MockProvider(), llm=LLMConfig(), privacy=PrivacyConfig())


def test_facts_hide_the_account_name(db: Database, home: Path) -> None:
    scan = scan_tree(home)
    facts = service(db, home, []).facts(node(scan, "Downloads", "archive.zip"), "en")
    assert "tester" not in json.dumps(facts)
    assert facts["rule_verdict"] in {"safe", "review", "keep"}
    assert facts["name"] == "archive.zip"
    prompt = build_explain_prompt(facts, "what?", history=[("a", "b")] * 5, username="tester")
    payload = json.loads(prompt.user)
    assert len(payload["history"]) == 2
    assert "verdict" in schema_for(prompt)["properties"]


def test_explain_never_lowers_the_risk(db: Database) -> None:
    class Eager:
        name = "eager"
        model = "x"

        def complete(self, prompt: Prompt) -> Completion:
            body = json.dumps({"answer": "delete it!", "verdict": "safe"})
            return Completion(text=body, provider="eager", model="x")

    item = {"name": "pagefile.sys", "rule_verdict": "keep", "rule_note": "no"}
    assert advisor(db, Eager()).explain(item, "delete?").risk == "keep"
    safe = {"name": "a.tmp", "rule_verdict": "safe", "rule_note": "temp"}
    assert advisor(db, Eager()).explain(safe, "delete?").risk == "safe"
    offline = advisor(db).explain(safe, "what?", language="en")
    assert "temp" in offline.text and offline.risk == RiskLevel.SAFE.value


def test_explain_falls_back(db: Database) -> None:
    class Silent:
        name = "silent"
        model = "x"

        def complete(self, prompt: Prompt) -> Completion:
            return Completion(text="?", provider="silent", model="x")

    answer = advisor(db, Silent()).explain({"rule_verdict": "review", "rule_note": "n"}, "q")
    assert answer.provider == "rules" and answer.error and answer.risk == "review"


def test_groq_provider_request() -> None:
    sent: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        sent["url"] = str(request.url)
        sent.update(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    config = LLMConfig(provider="groq", model="openai/gpt-oss-120b", offline_mode=False)
    provider = create_provider(
        config, "test-key", client=httpx.Client(transport=httpx.MockTransport(handler))
    )
    assert isinstance(provider, GroqProvider)
    provider.complete(build_explain_prompt({}, "q"))
    assert sent["url"] == "https://api.groq.com/openai/v1/chat/completions"
    assert sent["reasoning_effort"] == "low"
    assert sent["max_tokens"] >= 4096
    other = GroqProvider(model="qwen", api_key="k", base_url="https://x")
    assert other._extra_options() == {}
    other.close()
    offline = config.model_copy(update={"offline_mode": True})
    assert create_provider(offline, "k").name == "mock"


# -- elevation ----------------------------------------------------------------
def test_relaunch_command_and_result() -> None:
    program, parameters = relaunch_command(
        ["TidyAI.exe", RESTART_FLAG], frozen=True, executable=r"C:\a b\TidyAI.exe"
    )
    assert program == r"C:\a b\TidyAI.exe"
    assert parameters == RESTART_FLAG
    assert relaunch_command(["x"], frozen=False)[1] == f"-m tidyai {RESTART_FLAG}"
    assert relaunch_as_admin(lambda _program, _parameters: 42)
    assert not relaunch_as_admin(lambda _program, _parameters: 5)  # refused

    def failing(_program: str, _parameters: str) -> int:
        raise OSError

    assert not relaunch_as_admin(failing)


def test_restarted_instance_waits_for_the_lock() -> None:
    class Guard:
        def __init__(self, free_after: int) -> None:
            self.calls = 0
            self.free_after = free_after

        def acquire(self) -> bool:
            self.calls += 1
            return self.calls > self.free_after

    assert acquire_instance(Guard(2), wait_s=5)  # type: ignore[arg-type]
    assert not acquire_instance(Guard(1))  # type: ignore[arg-type]


# -- UI -------------------------------------------------------------------------
class Confirm:
    def __init__(self, *args: object) -> None:
        pass

    def exec(self) -> bool:
        return True


@pytest.mark.ui
def test_disk_page_browse_chat_and_recycle(
    qtbot: QtBot, services: Services, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(analyzer_ui, "MessageBox", Confirm)
    trashed: list[str] = []
    services.analyzer = service(services.db, home, trashed)
    services.advisor = advisor(services.db)
    window = MainWindow(services)
    qtbot.addWidget(window)
    window.resize(1200, 800)
    window.show()
    window.show_page("analyzer")
    page = window.analyzer_page
    assert not page.delete_button.isEnabled()
    page.set_target(str(home))
    page.start_scan()
    qtbot.waitUntil(lambda: page.scan is not None and not page._busy, timeout=5000)
    assert page.tables["folder"].topLevelItemCount() == 3
    assert page.tables["largest"].topLevelItemCount() == 5
    assert page.treemap.tiles

    downloads = node(page.scan, "Downloads")
    rect = next(rect for item, _, rect in page.treemap.tiles if item is downloads)
    assert page.treemap.tile_at(rect.x + 1, rect.y + 1) is downloads
    deepest = [item for item, _, _ in page.treemap.tiles if item is not None]
    assert any(item.parent is downloads for item in deepest)  # nested levels
    page.treemap.grab()
    page.open_folder(downloads)
    assert page.up_button.isEnabled()
    archive = node(page.scan, "Downloads", "archive.zip")
    page.show_tab("folder")
    page.select(archive)
    assert page.name_label.text() == "archive.zip"

    page.ask(page.chips[1].text())
    qtbot.waitUntil(lambda: not page._asking, timeout=5000)
    assert len(page._history()) == 1

    page.recycle_current()
    qtbot.waitUntil(lambda: bool(trashed) and not page._busy, timeout=5000)
    assert archive not in downloads.children
    page.go_up()
    page.select(node(page.scan, "Documents"))
    page.recycle_current()
    qtbot.waitUntil(lambda: not page._busy and bool(page.blocked_label.text()), timeout=5000)
    assert len(trashed) == 1
    # Delete for good, with the confirmation answered "yes".
    answers = [False, True]
    texts: list[str] = []

    class Ask:
        def __init__(self, _title: str, body: str, _parent: object) -> None:
            texts.append(body)
            button = type("Button", (), {"setText": lambda _self, _text: None})
            self.yesButton, self.cancelButton = button(), button()

        def exec(self) -> bool:
            return answers.pop(0)

    monkeypatch.setattr(analyzer_ui, "MessageBox", Ask)
    page.open_folder(downloads)
    old = node(page.scan, "Downloads", "old")
    target = old.path
    page.select(old)
    page.forever_button.click()
    qtbot.waitUntil(lambda: len(texts) == 1 and not page._busy, timeout=5000)
    assert target.exists()
    page.select(old)
    page.delete_current_forever()
    qtbot.waitUntil(lambda: not target.exists() and not page._busy, timeout=5000)
    assert old not in downloads.children
    window.retranslate()


@pytest.mark.ui
def test_admin_button(qtbot: QtBot, services: Services, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(admin_ui, "MessageBox", Confirm)
    launched: list[bool] = []
    services.admin_checker = lambda: False
    services.elevator = lambda: launched.append(True) is None
    window = MainWindow(services)
    qtbot.addWidget(window)
    window.show()
    button = window.cleaner_page.admin
    window.cleaner_page._busy = True
    button.request()
    assert not launched  # never restart in the middle of a cleanup
    window.cleaner_page._busy = False
    button.request()
    assert launched and not window.isVisible()

    services.admin_checker = lambda: True
    elevated = admin_ui.AdminButton(services)
    qtbot.addWidget(elevated)
    assert elevated.elevated and not elevated.button.isVisibleTo(elevated)


def test_rule_text_keeps_commands() -> None:
    note = "Run 'powercfg /h off' as administrator."
    prompt = build_explain_prompt({"name": "hiberfil.sys", "rule_note": note}, "q")
    assert json.loads(prompt.user)["item"]["rule_note"] == note


@pytest.mark.ui
def test_disk_page_layout_follows_width_and_breadcrumbs(
    qtbot: QtBot, services: Services, home: Path
) -> None:
    services.analyzer = service(services.db, home, [])
    services.admin_checker = lambda: True
    page = analyzer_ui.AnalyzerPage(services)
    qtbot.addWidget(page)
    page.resize(1700, 900)
    page.show()
    table = page.tables["folder"]
    assert page.browser.orientation() == Qt.Orientation.Vertical
    assert not table.isColumnHidden(3)
    page.resize(1000, 650)
    qtbot.waitUntil(lambda: table.isColumnHidden(3), timeout=2000)
    page.set_target(str(home))
    assert page.capacity_label.text()
    page.start_scan()
    qtbot.waitUntil(lambda: page.scan is not None and not page._busy, timeout=5000)
    downloads = node(page.scan, "Downloads")
    # A click in the map opens the tree down to that item.
    deep = node(page.scan, "Downloads", "old")
    page.treemap.selected.emit(deep)
    row = table.currentItem()
    assert row.data(0, Qt.ItemDataRole.UserRole) is deep
    assert row.parent().data(0, Qt.ItemDataRole.UserRole) is downloads
    assert row.parent().isExpanded()
    table.itemDoubleClicked.emit(row.parent(), 0)
    assert page.folder is page.scan.root
    page.reveal(page.scan.root)
    page.open_folder(node(page.scan, "Downloads", "old"))
    page.reveal(downloads)  # outside the open folder: nothing happens
    assert [item.name for item in page.crumbs.nodes][1:] == ["Downloads", "old"]
    page.crumbs.chosen.emit(downloads)
    qtbot.waitUntil(lambda: page.folder is downloads, timeout=2000)
    page.select(node(page.scan, "Downloads", "archive.zip"))
    assert page.size_label.text() == "2.9 KB"
    for name in ("folder", "largest", "types"):
        page.show_tab(name)
        page.tables[name].grab()
    page.treemap.grab()


@pytest.mark.ui
def test_disk_page_removes_several_items(
    qtbot: QtBot, services: Services, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("one", "two"):
        (home / "Downloads" / name).mkdir()
        (home / "Downloads" / name / "data.bin").write_bytes(b"x" * 2048)
    answers = [False, True]
    bodies: list[str] = []

    class Ask:
        def __init__(self, _title: str, body: str, _parent: object) -> None:
            bodies.append(body)
            button = type("Button", (), {"setText": lambda _self, _text: None})
            self.yesButton, self.cancelButton = button(), button()

        def exec(self) -> bool:
            return answers.pop(0)

    monkeypatch.setattr(analyzer_ui, "MessageBox", Ask)
    services.analyzer = service(services.db, home, [])
    window = MainWindow(services)
    qtbot.addWidget(window)
    window.resize(1300, 800)
    window.show()
    window.show_page("analyzer")
    page = window.analyzer_page
    page.set_target(str(home))
    page.start_scan()
    qtbot.waitUntil(lambda: page.scan is not None and not page._busy, timeout=5000)
    downloads = node(page.scan, "Downloads")
    one, two = node(page.scan, "Downloads", "one"), node(page.scan, "Downloads", "two")
    documents = node(page.scan, "Documents")
    inner = node(page.scan, "Downloads", "one", "data.bin")
    table = page.tables["folder"]
    page.reveal(inner)
    page.reveal(two)
    rows = {}
    stack = [table.invisibleRootItem()]
    while stack:
        row = stack.pop()
        for index in range(row.childCount()):
            child = row.child(index)
            rows[id(child.data(0, Qt.ItemDataRole.UserRole))] = child
            stack.append(child)
    table.clearSelection()
    for item in (one, two, inner, documents):
        rows[id(item)].setSelected(True)
    assert len(page.chosen) == 4 and page.current is None
    # A folder already covers the file inside it.
    assert sorted(item.name for item in page.targets()) == ["Documents", "one", "two"]
    assert "4" in page.name_label.text() and page.forever_button.isEnabled()
    window.retranslate()
    assert page.selection_menu().menuActions()

    rows = {}
    page.select_many([one, two, inner, documents])
    page.delete_current_forever()
    qtbot.waitUntil(lambda: len(bodies) == 1 and not page._busy, timeout=5000)
    assert one.path.exists() and "Documents" in bodies[0]  # listed as skipped
    page.delete_current_forever()
    qtbot.waitUntil(lambda: len(downloads.children) < 4 and not page._busy, timeout=5000)
    left = {item.name for item in downloads.children}
    assert not {"one", "two"} & left
    assert not (home / "Downloads" / "one").exists()
    assert (home / "Documents").exists() and not page.chosen
    # The folder that was open stays open.
    top = table.invisibleRootItem()
    opened = [
        top.child(index)
        for index in range(top.childCount())
        if top.child(index).data(0, Qt.ItemDataRole.UserRole) is downloads
    ]
    assert opened[0].isExpanded()


def ignore_real_temp(monkeypatch: pytest.MonkeyPatch) -> None:
    """pytest folders live in %TEMP%, where the rules call everything safe."""
    monkeypatch.setattr(knowledge, "_in_system_temp", lambda _parts: False)


def test_investigate_finds_safe_and_large_items(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ignore_real_temp(monkeypatch)
    cache = home / "AppData" / "Local" / "SomeApp" / "Cache"
    cache.mkdir(parents=True)
    (cache / "blob").write_bytes(b"x" * 50_000)
    game = home / "Games" / "Wrapper" / "Title"
    game.mkdir(parents=True)
    (game / "data.pak").write_bytes(b"x" * 90_000)
    scan = scan_tree(home)
    safe = known_safe(scan.root, "uk", min_bytes=10_000)
    assert [item.node.name for item in safe] == ["Cache"]
    assert safe[0].risk is RiskLevel.SAFE and safe[0].note
    large = biggest(scan.root, "en", skip=(safe[0].node,))
    names = [item.node.name for item in large]
    # Wrapper folders are looked through, and nothing is listed twice.
    assert names[0] == "Title" and "Cache" not in names and "Games" not in names
    assert all(item.node is not safe[0].node.parent for item in large)
    assert len(biggest(scan.root, "en", limit=2)) == 2
    everything, rest = investigate(scan.root, "uk")
    assert not everything and rest  # all below the real size threshold


def test_model_can_only_be_stricter(home: Path) -> None:
    scan = scan_tree(home)
    junk = node(scan, "AppData", "Local", "Temp")
    other = node(scan, "Downloads")
    findings = [
        Finding(junk, RiskLevel.SAFE, "rule note"),
        Finding(other, RiskLevel.REVIEW, "other note"),
    ]
    candidates = candidates_for(findings)
    assert [item.id for item in candidates] == ["n0", "n1"]

    def verdict(item_id: str, risk: RiskLevel) -> Verdict:
        return Verdict(item_id=item_id, final_risk=risk, rule_risk=risk, reason="because")

    advice = Advice(
        used=True,
        provider="ollama",
        summary="short",
        verdicts={"n0": verdict("n0", RiskLevel.KEEP)},
    )
    rows = merge(findings, advice)
    assert [row.risk for row in rows] == [RiskLevel.REVIEW, RiskLevel.KEEP]
    assert "because" in rows[1].note and rows[0].note == "other note"
    offline = merge(findings, Advice(used=False))
    assert offline[0].node is junk and offline[0].note == "rule note"
    assert outer_size([junk, junk.parent]) == junk.parent.size


@pytest.mark.ui
def test_disk_page_analysis(
    qtbot: QtBot, services: Services, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(analyzer_ui, "MessageBox", Confirm)
    ignore_real_temp(monkeypatch)
    cache = home / "AppData" / "Local" / "SomeApp" / "Cache"
    cache.mkdir(parents=True)
    (cache / "blob").write_bytes(b"x" * 50_000)
    monkeypatch.setattr(
        analyzer_ui,
        "investigate",
        lambda folder, language: (
            known_safe(folder, language, min_bytes=10_000),
            biggest(folder, language, limit=3),
        ),
    )
    services.analyzer = service(services.db, home, [])
    services.advisor = advisor(services.db)
    window = MainWindow(services)
    qtbot.addWidget(window)
    window.resize(1300, 800)
    window.show()
    window.show_page("analyzer")
    page = window.analyzer_page
    page.analyze_folder()  # nothing scanned yet
    assert page.tab == "insight" and not page.insight.rows
    page.set_target(str(home))
    page.start_scan()
    qtbot.waitUntil(lambda: page.scan is not None and not page._busy, timeout=5000)
    page.insight.run_button.click()
    qtbot.waitUntil(lambda: bool(page.insight.rows) and not page._analysing, timeout=5000)
    assert "Cache" in page.insight.summary.text()
    assert page.insight.safe_button.isEnabled()
    page.insight.safe_button.click()
    chosen = page.targets()
    mine = node(page.scan, "AppData", "Local", "SomeApp", "Cache")
    assert mine in chosen and {item.name for item in chosen} == {"Cache"}
    window.retranslate()
    page.select_safe()
    before = len(page.insight.rows)
    app = mine.parent
    assert app is not None
    page.recycle_current()
    qtbot.waitUntil(lambda: not page._busy and mine not in app.children, timeout=5000)
    assert len(page.insight.rows) < before
    assert mine not in [row.node for row in page.insight.rows]
    page._on_analysis_failed("boom")
    assert page.insight.run_button.isEnabled()


def test_folders_with_real_data_are_not_called_caches(monkeypatch: pytest.MonkeyPatch) -> None:
    ignore_real_temp(monkeypatch)
    package = Path(r"C:\Users\me\AppData\Local\Packages\Some.App_1\LocalCache")
    saves = package / "Roaming" / "saves" / "world"
    install = Path(r"C:\Users\me\AppData\Local\Game\InstallCache")
    for path in (package, saves, install):
        assert describe(path, is_dir=True).risk is not RiskLevel.SAFE, path
    # A real cache inside them is still recognised.
    assert describe(package / "GPUCache", is_dir=True).risk is RiskLevel.SAFE


def test_collector_is_paused_only_during_the_scan(home: Path) -> None:
    seen: list[bool] = []

    def watch(_progress: object) -> None:  # pragma: no cover - small trees finish fast
        seen.append(gc.isenabled())

    assert gc.isenabled()
    scan_tree(home, progress=watch)
    assert gc.isenabled() and not any(seen)
    with pytest.raises(RuntimeError), _collector_paused():
        assert not gc.isenabled()
        raise RuntimeError
    assert gc.isenabled()
    # A caller who had switched it off keeps it off.
    gc.disable()
    try:
        scan_tree(home)
        assert not gc.isenabled()
    finally:
        gc.enable()
