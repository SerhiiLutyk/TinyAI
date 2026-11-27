"""The user's decisions and the locally trained model."""

from __future__ import annotations

import shutil
from dataclasses import replace
from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

from tests.integration.test_pipeline import _service, environment  # noqa: F401
from tidyai.analyzer import AnalyzerService
from tidyai.analyzer.scan import scan_tree
from tidyai.cleaner import CleanEnvironment
from tidyai.core.container import Services
from tidyai.core.db import Database
from tidyai.core.decisions import KeptPaths
from tidyai.ml import ModelService
from tidyai.ml.dataset import Example, collect
from tidyai.ml.features import extract
from tidyai.ml.harvest import harvest, this_pc
from tidyai.ml.labeling import Candidate, candidates
from tidyai.ml.model import CLASSES, Classifier, Sample
from tidyai.ml.service import COMPARE_FROM, FOLDS, evaluate
from tidyai.safety import RiskLevel
from tidyai.ui.main_window import MainWindow
from tidyai.ui.widgets import ml_card
from tidyai.ui.widgets.labeling_dialog import LabelingDialog
from tidyai.ui.widgets.ml_card import describe_report


def test_features_ignore_the_account_name_and_letter_case() -> None:
    first = extract(r"C:\Users\Olena\AppData\Local\Temp\Setup_123.TMP", 5000)
    second = extract(r"c:\users\petro\appdata\local\temp\setup_999.tmp", 5000)
    assert first == second
    assert "ext=.tmp" in first and "p1=temp" in first and "word=setup" in first
    assert not any("olena" in token for token in first)
    assert "ext=<none>" in extract(r"C:\data\folder", 0)


def _toy() -> list[Sample]:
    labels = (("Temp", ".tmp", 0), ("Downloads", ".exe", 1), ("Documents", ".docx", 2))
    return [
        Sample(extract(rf"C:\Users\a\{folder}\file{number}{suffix}", 1000 + number), label)
        for folder, suffix, label in labels
        for number in range(30)
    ]


def test_classifier_learns_and_survives_saving(tmp_path: Path) -> None:
    model = Classifier.train(_toy())
    for path, expected in (
        (r"C:\Users\b\Temp\other.tmp", RiskLevel.SAFE),
        (r"C:\Users\b\Downloads\tool.exe", RiskLevel.REVIEW),
        (r"C:\Users\b\Documents\letter.docx", RiskLevel.KEEP),
    ):
        verdict, sure = model.predict(extract(path, 1500))
        assert verdict is expected and sure > 0.8
    assert abs(sum(model.probabilities([])) - 1) < 1e-9
    assert Classifier.train([]).weights == {}

    target = tmp_path / "model.json"
    model.save(target, {"note": 1})
    loaded, data = Classifier.load(target)
    assert data["note"] == 1
    tokens = extract(r"C:\x\Temp\a.tmp", 10)
    assert loaded.predict(tokens)[0] is model.predict(tokens)[0]
    for broken in ("[]", '{"format": 99}', '{"format": 1, "classes": ["safe"]}', "not json"):
        target.write_text(broken, encoding="utf-8")
        with pytest.raises(ValueError):
            Classifier.load(target)
    classes = [level.value for level in CLASSES]
    target.write_text(
        f'{{"format": 1, "classes": {classes}, "bias": [0], "weights": {{}}}}'.replace("'", '"'),
        encoding="utf-8",
    )
    with pytest.raises(ValueError):
        Classifier.load(target)


def test_kept_paths_protect_inside_and_around() -> None:
    kept = KeptPaths([r"C:\Data\Photos"])
    assert kept.protects(r"c:\data\photos")
    assert kept.protects(r"C:\Data\Photos\2024\a.jpg")
    assert kept.protects(r"C:\Data")  # deleting it would take the photos along
    assert not kept.covers(r"C:\Data")
    assert not kept.protects(r"C:\Data\Photos2")
    assert not KeptPaths().protects(r"C:\Data")


def test_decisions_are_stored_once_per_path(db: Database) -> None:
    db.set_decision(r"C:\A\file.bin", "safe", size_bytes=1)
    db.set_decision(r"c:\a\FILE.bin", "keep", size_bytes=2, rule_risk="review")
    (only,) = db.list_decisions()
    assert only.verdict == "keep" and only.size_bytes == 2 and only.rule_risk == "review"
    assert db.kept_paths().protects(r"C:\A\file.bin")
    db.remove_decision(r"C:\A\File.bin")
    assert db.list_decisions() == [] and len(db.kept_paths()) == 0


def _record(db: Database, paths: list[str], risk: str) -> None:
    scan = db.start_scan("clean")
    db.add_scan_items(
        scan,
        [
            {
                "candidate_id": str(index),
                "category": "temp",
                "path": path,
                "size_bytes": 100,
                "file_count": 1,
                "risk": risk,
            }
            for index, path in enumerate(paths)
        ],
    )


def test_dataset_prefers_the_user(db: Database) -> None:
    _record(db, [r"C:\x\Temp\a.tmp", r"C:\x\Temp\b.tmp"], "safe")
    db.set_decision(r"C:\x\Temp\a.tmp", "keep")
    examples = {example.path: example for example in collect(db)}
    mine = examples[r"C:\x\Temp\a.tmp"]
    assert mine.source == "user" and mine.label is RiskLevel.KEEP
    assert mine.rule is RiskLevel.SAFE  # remembered for the comparison
    assert examples[r"C:\x\Temp\b.tmp"].source == "scan"
    assert {example.source for example in examples.values()} == {"user", "scan", "seed"}


def test_evaluation_keeps_folders_apart_and_compares_with_rules() -> None:
    assert evaluate([]).tested == 0
    assert "замало" in describe_report(evaluate([]))
    examples = []
    for folder in range(200):
        label = RiskLevel.SAFE if folder % 2 else RiskLevel.KEEP
        word = "Cache" if label is RiskLevel.SAFE else "Documents"
        for number in range(2):
            examples.append(
                Example(
                    rf"C:\u\{word}\f{folder}\item{number}.dat",
                    100,
                    label,
                    "user",
                    RiskLevel.REVIEW,
                )
            )
    # Both files of a folder are always examined together.
    assert all(
        a.group % FOLDS == b.group % FOLDS
        for a, b in zip(examples[::2], examples[1::2], strict=True)
    )
    report = evaluate(examples)
    assert report.tested == len(examples) and report.user_tested >= COMPARE_FROM
    assert report.false_alarms < 0.1 and not report.weak
    poor = replace(report, dangerous=0.5)
    assert poor.weak and describe_report(poor).startswith("Увага")
    assert report.accuracy > 0.9 > report.baseline
    assert report.dangerous < 0.1
    assert report.rules_accuracy == 0.0 and report.user_accuracy > 0.9
    assert describe_report(report).count("\n") >= 3


def test_model_service_trains_saves_and_stays_quiet_when_unsure(
    db: Database, tmp_path: Path
) -> None:
    path = tmp_path / "model.json"
    service = ModelService(db, path)
    assert not service.trained and service.opinion(r"C:\a.tmp", 1) is None
    _record(db, [rf"C:\x\Temp\f{n}\a{n}.tmp" for n in range(80)], "safe")
    report = service.train()
    assert report.from_scans == 80 and report.trained_at and path.exists()
    again = ModelService(db, path)
    assert again.trained and again.report == report
    opinion = again.opinion(r"C:\x\Temp\new\b.tmp", 100)
    assert opinion is not None and opinion[0] is RiskLevel.SAFE and opinion[1] >= 0.8
    path.write_text("damaged", encoding="utf-8")
    assert not ModelService(db, path).trained


def test_kept_items_are_never_deleted(
    db: Database,
    environment: CleanEnvironment,  # noqa: F811
    tmp_path: Path,
) -> None:
    kept = environment.local_appdata / "Temp" / "a.tmp"
    db.set_decision(str(kept), "keep")
    service = _service(db, environment, tmp_path / "trash")
    result = service.scan()
    report = service.clean(result, ["temp"])
    assert report.deleted == 0 and kept.exists()
    assert any("user_keep" in error for error in report.errors)

    scan = scan_tree(environment.local_appdata)
    disk = AnalyzerService(db, trash=shutil.rmtree)
    folder = next(node for node in scan.root.children if node.name == "Temp")
    assert disk.check_delete(folder).reason == "user_keep"
    assert disk.check_delete(folder.children[0], permanent=True).reason == "user_keep"
    assert kept.exists()


@pytest.mark.ui
def test_cleaner_page_uses_decisions_and_model(
    qtbot: QtBot,
    services: Services,
    environment: CleanEnvironment,  # noqa: F811
    tmp_path: Path,
) -> None:
    second = environment.local_appdata / "Temp" / "b.tmp"
    second.write_bytes(b"b" * 100)
    services.cleaner = _service(services.db, environment, tmp_path / "trash")

    class Sure:
        trained = True
        report = None

        def opinion(self, path: Path, size: int) -> tuple[RiskLevel, float] | None:
            return (RiskLevel.REVIEW, 0.93) if path.name == "b.tmp" else None

    services.model = Sure()
    window = MainWindow(services)
    qtbot.addWidget(window)
    page = window.cleaner_page

    def scan() -> dict[str, object]:
        page.start_scan()
        qtbot.waitUntil(lambda: page._result is not None and not page._busy, timeout=5000)
        return {item.path.name: item for item in page._listed_items()}

    items = scan()
    assert len(page._selected_items()) == 2  # the model is off by default
    services.config.ml.enabled = True
    page._result = None
    items = scan()
    assert [item.path.name for item in page._selected_items()] == ["a.tmp"]

    page.decide([items["a.tmp"].id], "keep")
    assert page._selected_items() == ()
    row = next(
        page.preview.topLevelItem(i)
        for i in range(page.preview.topLevelItemCount())
        if page.preview.topLevelItem(i).data(0, 0x0100) == items["a.tmp"].id
    )
    assert services.db.list_decisions()[0].rule_risk == "safe"
    row.setCheckState(0, row.checkState(0).Checked)
    assert page._selected_items() == ()  # ticking does not override "keep"
    page.decide([items["a.tmp"].id], None)
    assert services.db.list_decisions() == []


@pytest.mark.ui
def test_disk_decision_and_settings_card(qtbot: QtBot, services: Services, tmp_path: Path) -> None:
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "a.log").write_bytes(b"x" * 10)
    services.model = ModelService(services.db, tmp_path / "model.json")
    window = MainWindow(services)
    qtbot.addWidget(window)
    window.show()
    window.show_page("analyzer")
    page = window.analyzer_page
    page.set_target(str(tmp_path / "data"))
    page.start_scan()
    qtbot.waitUntil(lambda: page.scan is not None and not page._busy, timeout=5000)
    node = page.scan.root.children[0]
    page.select(node)
    page.decide([node], "keep")
    assert page.badge.text() and "Зберегти" in page.note_label.text()

    window.show_page("settings")
    card = window.settings_page.model_card
    card.refresh()
    assert not card.use_switch.isEnabled()
    card.train()
    qtbot.waitUntil(lambda: not card._training, timeout=20000)
    assert card.use_switch.isEnabled() and not card.use_switch.isChecked()
    card.use_switch.setChecked(True)
    assert services.config.ml.enabled
    window.retranslate()


def test_candidates_are_varied_undecided_and_existing(db: Database, tmp_path: Path) -> None:
    crowded = tmp_path / "crowded"
    own = tmp_path / "home" / "Documents"
    for folder in (crowded, own, own / "deep" / "er" / "est", tmp_path / "other"):
        folder.mkdir(parents=True, exist_ok=True)
    for number in range(20):
        (crowded / f"{number}.tmp").write_bytes(b"x")
    (tmp_path / "other" / "one.log").write_bytes(b"x")
    for name in ("a.docx", "b.docx", "c.docx", "d.docx", ".hidden", "desktop.ini"):
        (own / name).write_bytes(b"x")
    (own / "deep" / "er" / "est" / "far.txt").write_bytes(b"x")
    _record(
        db,
        [str(crowded / f"{n}.tmp") for n in range(20)]
        + [str(tmp_path / "other" / "one.log"), str(tmp_path / "gone.tmp")],
        "safe",
    )
    db.set_decision(str(crowded / "0.tmp"), "safe")
    found = candidates(db, roots=[own, tmp_path / "missing"], limit=8)
    names = [Path(item.path).name for item in found]
    assert len(found) == 8 and len(set(names)) == 8
    assert "one.log" in names[:4]  # the crowded folder does not go first alone
    assert "0.tmp" not in names and "gone.tmp" not in names
    everything = {Path(i.path).name for i in candidates(db, roots=[own])}
    assert sum(name.endswith(".docx") for name in everything) == 3
    assert not everything & {".hidden", "desktop.ini", "far.txt"}


@pytest.mark.ui
def test_labeling_dialog_stores_answers(
    qtbot: QtBot, services: Services, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    items = [Candidate(str(tmp_path / f"{n}.bin"), 10, "review") for n in range(3)]
    window = MainWindow(services)
    qtbot.addWidget(window)
    dialog = LabelingDialog(services.db, items, window)
    dialog.buttons["keep"].click()
    dialog.answer(None)
    dialog.answer("safe")
    assert dialog.current is None and dialog.saved == 2
    assert not dialog.buttons["keep"].isEnabled()
    dialog.answer("safe")  # nothing left: ignored
    stored = {d.path: (d.verdict, d.rule_risk) for d in services.db.list_decisions()}
    assert stored == {items[0].path: ("keep", "review"), items[2].path: ("safe", "review")}

    card = window.settings_page.model_card
    card._on_candidates([])
    assert "Нема" in card.status.text()
    monkeypatch.setattr(ml_card.LabelingDialog, "exec", lambda self: self.answer("review"))
    card._on_candidates(items[1:2])
    assert "1" in card.status.text() and card.label_button.isEnabled()


def test_disk_sample_is_small_varied_and_reported_apart(db: Database, tmp_path: Path) -> None:
    for folder in range(12):
        place = tmp_path / "disk" / f"Documents{folder}"
        place.mkdir(parents=True)
        for number in range(5):
            (place / f"{number}.docx").write_bytes(b"x")
    found = harvest([(tmp_path / "disk", 100), (tmp_path / "missing", 5)])
    assert len(found) == 36  # three from each folder
    assert {example.source for example in found} == {"disk"}
    assert len(harvest([(tmp_path / "disk", 4)])) == 4
    assert [e.path for e in harvest([(tmp_path / "disk", 10)])] == [
        e.path for e in harvest([(tmp_path / "disk", 10)])
    ]
    assert all(str(root) and limit > 0 for root, limit in this_pc())

    _record(db, [found[0].path], "safe")
    examples = {e.path: e for e in collect(db, found)}
    assert examples[found[0].path].source == "scan"  # a search knows better
    report = ModelService(db, tmp_path / "m.json", harvest=lambda: found).train()
    assert report.from_disk == 35 and report.disk_tested == 35 and report.tested == 1
    assert "незнайомих тек диска" in describe_report(report)
