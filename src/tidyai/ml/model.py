"""A small classifier written from scratch: multinomial logistic regression.

Each token has one weight per class.  The class scores are the sums of the
weights of an item's tokens, turned into probabilities by softmax.  Training is
stochastic gradient descent with L2 regularisation.  No third-party library is
needed and the whole model is a readable JSON file.
"""

from __future__ import annotations

import json
import math
import random
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from tidyai.safety import RiskLevel

CLASSES = (RiskLevel.SAFE, RiskLevel.REVIEW, RiskLevel.KEEP)
FORMAT = 1


@dataclass(frozen=True)
class Sample:
    tokens: Sequence[str]
    label: int
    weight: float = 1.0


def softmax(scores: Sequence[float]) -> list[float]:
    top = max(scores)
    exps = [math.exp(score - top) for score in scores]
    total = sum(exps)
    return [value / total for value in exps]


@dataclass
class Classifier:
    weights: dict[str, list[float]] = field(default_factory=dict)
    bias: list[float] = field(default_factory=lambda: [0.0] * len(CLASSES))

    def probabilities(self, tokens: Sequence[str]) -> list[float]:
        # Scaling by the number of tokens keeps long paths from shouting.
        scale = 1.0 / math.sqrt(len(tokens)) if tokens else 0.0
        scores = list(self.bias)
        for token in tokens:
            row = self.weights.get(token)
            if row is not None:
                for index, value in enumerate(row):
                    scores[index] += value * scale
        return softmax(scores)

    def predict(self, tokens: Sequence[str]) -> tuple[RiskLevel, float]:
        chances = self.probabilities(tokens)
        best = max(range(len(chances)), key=chances.__getitem__)
        return CLASSES[best], chances[best]

    @classmethod
    def train(
        cls,
        samples: Sequence[Sample],
        *,
        epochs: int = 15,
        rate: float = 0.5,
        decay: float = 1e-4,
        seed: int = 7,
    ) -> Classifier:
        model = cls()
        if not samples:
            return model
        # Rare classes count for more, or the model would simply ignore them.
        mass = [0.0] * len(CLASSES)
        for sample in samples:
            mass[sample.label] += sample.weight
        present = sum(1 for value in mass if value)
        total = sum(mass)
        balance = [math.sqrt(total / (present * value)) if value else 0.0 for value in mass]

        order = list(range(len(samples)))
        shuffle = random.Random(seed)
        for epoch in range(epochs):
            shuffle.shuffle(order)
            step = rate / (1.0 + 0.3 * epoch)
            for index in order:
                sample = samples[index]
                chances = model.probabilities(sample.tokens)
                strength = step * min(sample.weight * balance[sample.label], 10.0)
                errors = [
                    chance - (1.0 if position == sample.label else 0.0)
                    for position, chance in enumerate(chances)
                ]
                scale = 1.0 / math.sqrt(len(sample.tokens)) if sample.tokens else 0.0
                for position, error in enumerate(errors):
                    model.bias[position] -= strength * error * 0.1
                for token in sample.tokens:
                    row = model.weights.setdefault(token, [0.0] * len(CLASSES))
                    for position, error in enumerate(errors):
                        row[position] -= strength * (error * scale + decay * row[position])
        return model

    def save(self, path: Path, extra: dict[str, object] | None = None) -> None:
        data = {
            "format": FORMAT,
            "classes": [level.value for level in CLASSES],
            "bias": [round(value, 5) for value in self.bias],
            "weights": {
                token: [round(value, 4) for value in row]
                for token, row in self.weights.items()
                if any(abs(value) >= 0.001 for value in row)
            },
            **(extra or {}),
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        temporary.replace(path)

    @classmethod
    def load(cls, path: Path) -> tuple[Classifier, dict[str, object]]:
        """Raises ``OSError`` or ``ValueError`` for a missing or damaged file."""
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("format") != FORMAT:
            raise ValueError("unknown model format")
        if data.get("classes") != [level.value for level in CLASSES]:
            raise ValueError("unexpected classes")
        size = len(CLASSES)
        try:
            bias = [float(value) for value in data["bias"]]
            weights = {
                str(token): [float(value) for value in row]
                for token, row in data["weights"].items()
            }
        except (KeyError, TypeError, AttributeError) as exc:
            raise ValueError("damaged model") from exc
        if len(bias) != size or any(len(row) != size for row in weights.values()):
            raise ValueError("damaged model")
        return cls(weights, bias), data
