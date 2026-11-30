"""Train the local model, measure it honestly and ask it for opinions.

The model is only ever a second opinion that can make a verdict stricter.  It is
measured on branches of the folder tree it has not seen (cross-validation); the
model that is saved is then trained on everything.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

from loguru import logger

from tidyai.core import paths
from tidyai.core.db import Database
from tidyai.ml.dataset import WEIGHTS, Example, collect
from tidyai.ml.features import extract
from tidyai.ml.model import CLASSES, Classifier, Sample
from tidyai.safety import RiskLevel

#: An opinion below this confidence is not shown and changes nothing.
CONFIDENT = 0.8
#: Warnings shown with the examination.
WEAK_MARGIN = 0.15
WEAK_DANGER = 0.2
#: Parts the examples are split into; each is examined by a model of the others.
FOLDS = 5
#: Own decisions needed in the examination before model and rules are compared.
COMPARE_FROM = 10


@dataclass(frozen=True)
class Report:
    """What the examination showed.  Shares are between 0 and 1."""

    total: int = 0
    from_user: int = 0
    from_scans: int = 0
    from_disk: int = 0
    #: The same examination on files taken from many folders of the disk.
    disk_tested: int = 0
    disk_accuracy: float = 0.0
    disk_dangerous: float = 0.0
    disk_false_alarms: float = 0.0
    tested: int = 0
    accuracy: float = 0.0
    #: Accuracy of always answering with the commonest class.
    baseline: float = 0.0
    #: Share of items that must not be called safe, yet were.
    dangerous: float = 0.0
    risky_tested: int = 0
    #: Share of safe items the model would confidently untick.
    false_alarms: float = 0.0
    #: On the user's own decisions only; -1 when there are too few to say.
    user_tested: int = 0
    user_accuracy: float = -1.0
    rules_accuracy: float = -1.0
    trained_at: str = ""

    @property
    def weak(self) -> bool:
        """Barely better than guessing, or misses too much of what is not safe."""
        return bool(self.tested) and (
            self.accuracy < self.baseline + WEAK_MARGIN or self.dangerous > WEAK_DANGER
        )


def _sample(example: Example) -> Sample:
    return Sample(
        extract(example.path, example.size_bytes),
        CLASSES.index(example.label),
        WEIGHTS[example.source],
    )


def _answers(examples: Sequence[Example]) -> list[tuple[RiskLevel, float, Example]]:
    """What a model says about each item when its whole branch was hidden from it."""
    found: list[tuple[RiskLevel, float, Example]] = []
    for fold in range(FOLDS):
        test: list[Example] = []
        train: list[Example] = []
        for example in examples:
            held = example.source != "seed" and example.group % FOLDS == fold
            (test if held else train).append(example)
        if not test or not train:
            continue
        model = Classifier.train([_sample(example) for example in train])
        for example in test:
            answer, sure = model.predict(extract(example.path, example.size_bytes))
            found.append((answer, sure, example))
    return found


def _share(flags: Sequence[bool]) -> float:
    return sum(flags) / len(flags) if flags else 0.0


def _measure(answers: Sequence[tuple[RiskLevel, float, Example]]) -> tuple[float, float, float]:
    """``(accuracy, not-safe items called safe, safe items confidently doubted)``."""
    safe = RiskLevel.SAFE
    return (
        _share([answer is e.label for answer, _, e in answers]),
        _share([answer is safe for answer, _, e in answers if e.label is not safe]),
        _share(
            [
                answer is not safe and sure >= CONFIDENT
                for answer, sure, e in answers
                if e.label is safe
            ]
        ),
    )


def evaluate(examples: Sequence[Example]) -> Report:
    """Searches and the user's items are reported apart from the disk sample."""
    sources = Counter(example.source for example in examples)
    report = Report(
        total=len(examples),
        from_user=sources["user"],
        from_scans=sources["scan"],
        from_disk=sources["disk"],
    )
    every = _answers(examples)
    disk = [row for row in every if row[2].source == "disk"]
    if disk:
        accuracy, dangerous, alarms = _measure(disk)
        report = replace(
            report,
            disk_tested=len(disk),
            disk_accuracy=accuracy,
            disk_dangerous=dangerous,
            disk_false_alarms=alarms,
        )
    answers = [row for row in every if row[2].source != "disk"]
    if not answers:
        return report
    accuracy, dangerous, alarms = _measure(answers)
    commonest = Counter(e.label for _, _, e in answers).most_common(1)[0][1]
    compared = [(a, e) for a, _, e in answers if e.source == "user" and e.rule is not None]
    user_accuracy = rules_accuracy = -1.0
    if len(compared) >= COMPARE_FROM:
        user_accuracy = _share([a is e.label for a, e in compared])
        rules_accuracy = _share([e.rule is e.label for _, e in compared])
    return replace(
        report,
        tested=len(answers),
        accuracy=accuracy,
        baseline=commonest / len(answers),
        dangerous=dangerous,
        risky_tested=sum(e.label is not RiskLevel.SAFE for _, _, e in answers),
        false_alarms=alarms,
        user_tested=len(compared),
        user_accuracy=user_accuracy,
        rules_accuracy=rules_accuracy,
    )


class ModelService:
    def __init__(
        self,
        db: Database,
        path: Path | None = None,
        *,
        harvest: Callable[[], Sequence[Example]] | None = None,
    ) -> None:
        self.db = db
        #: Supplies the disk sample; without it nothing on the disk is read.
        self._harvest = harvest
        self.path = path or paths.data_dir() / "model.json"
        self._model: Classifier | None = None
        self._report: Report | None = None
        self._loaded = False

    def _load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        if not self.path.exists():
            return
        try:
            self._model, data = Classifier.load(self.path)
            stored = data.get("report")
            if isinstance(stored, dict):
                self._report = Report(**stored)
        except (OSError, ValueError, TypeError) as exc:
            logger.warning("Cannot use the local model {}: {}", self.path, exc)
            self._model = self._report = None

    @property
    def trained(self) -> bool:
        self._load()
        return self._model is not None

    @property
    def report(self) -> Report | None:
        self._load()
        return self._report

    def train(self) -> Report:
        examples = collect(self.db, self._harvest() if self._harvest else ())
        report = evaluate(examples)
        report = replace(report, trained_at=datetime.now(UTC).isoformat(timespec="seconds"))
        model = Classifier.train([_sample(example) for example in examples])
        model.save(self.path, {"report": asdict(report)})
        self._model, self._report, self._loaded = model, report, True
        return report

    def opinion(self, path: Path | str, size_bytes: int) -> tuple[RiskLevel, float] | None:
        """``(verdict, confidence)`` when the model is trained and sure enough."""
        self._load()
        if self._model is None:
            return None
        verdict, confidence = self._model.predict(extract(str(path), size_bytes))
        if confidence < CONFIDENT:
            return None
        return verdict, confidence
