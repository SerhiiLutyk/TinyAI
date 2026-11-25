"""Provider abstractions and the deterministic offline provider.

Real providers live in :mod:`tidyai.ai.http_provider`; the mock provider is part
of the base module so the app can run with no network access and no API key.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from tidyai.ai.models import Candidate
from tidyai.ai.plan import rule_answer, rule_explain, rule_plan
from tidyai.ai.prompt import Prompt
from tidyai.safety import RiskLevel


class ProviderError(RuntimeError):
    """Raised when a provider cannot answer (network, auth, malformed payload)."""


class ProviderUnavailableError(ProviderError):
    """Raised when a provider is configured but cannot be constructed."""


@dataclass(frozen=True)
class Completion:
    """Raw provider output plus telemetry."""

    text: str
    provider: str
    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: int = 0


@runtime_checkable
class AiProvider(Protocol):
    """Minimal synchronous interface implemented by every provider."""

    name: str
    model: str

    def complete(self, prompt: Prompt) -> Completion:
        """Return the model's raw text answer."""
        ...


_SAFE_TOKENS = (
    "cache",
    "temp",
    "tmp",
    "crashdump",
    "thumbcache",
    "iconcache",
    "prefetch",
    "reportqueue",
    "shadercache",
    "cacheddata",
)
_SAFE_SUFFIXES = (".tmp", ".log", ".dmp", ".old", ".bak", ".part", ".crdownload")
# Executables and installers are never auto-classified as safe, even inside a
# cache folder: a stray installer can be the user's only copy of something.
_PROGRAM_SUFFIXES = (
    ".exe",
    ".msi",
    ".msix",
    ".bin",
    ".dll",
    ".sys",
    ".scr",
    ".com",
    ".cpl",
    ".bat",
    ".cmd",
    ".ps1",
    ".vbs",
    ".jar",
)
_SENSITIVE_TOKENS = (
    "wallet",
    "password",
    "passport",
    "private",
    "secret",
    ".ssh",
    ".env",
    "key4.db",
    "logins.json",
    "documents",
    "desktop",
    "invoice",
    "tax",
    "photo",
    "backup",
    "save",
)


_REASONS_UK = {
    "Already protected by the rule engine.": "Уже захищено локальними правилами.",
    "Looks like personal or credential data; review manually.": (
        "Схоже на особисті або облікові дані — перевірте вручну."
    ),
    "An executable or installer; check it before recycling.": (
        "Програма чи інсталятор — перевірте перед видаленням."
    ),
    "Cache or temporary data; safe to recycle.": "Кеш або тимчасові дані — можна прибрати.",
    "Matches a known cache location.": "Відоме розташування кешу.",
    "Not enough context for an automatic decision.": ("Замало даних для автоматичного рішення."),
}


def _mock_verdict(candidate: Candidate) -> tuple[RiskLevel, str, float]:
    label = candidate.label.lower().strip()
    haystack = f"{candidate.label} {candidate.folder}".lower()
    if candidate.rule_risk is RiskLevel.KEEP:
        return RiskLevel.KEEP, "Already protected by the rule engine.", 0.95
    if any(token in haystack for token in _SENSITIVE_TOKENS):
        return RiskLevel.REVIEW, "Looks like personal or credential data; review manually.", 0.7
    # Classification of "is this junk" uses the file name only.  The folder is
    # used for the sensitive-data check above, but a cache folder must not turn
    # an arbitrary installer into "safe".
    if label.endswith(_PROGRAM_SUFFIXES):
        return RiskLevel.REVIEW, "An executable or installer; check it before recycling.", 0.6
    if candidate.kind == "junk" and (
        label.endswith(_SAFE_SUFFIXES) or any(token in label for token in _SAFE_TOKENS)
    ):
        return RiskLevel.SAFE, "Cache or temporary data; safe to recycle.", 0.85
    if candidate.rule_risk is RiskLevel.SAFE:
        return RiskLevel.SAFE, "Matches a known cache location.", 0.8
    return RiskLevel.REVIEW, "Not enough context for an automatic decision.", 0.5


class MockProvider:
    """Deterministic, offline provider used by default and in tests.

    It mimics a model's JSON answer using a small rule set, which keeps the
    whole application reproducible without an API key.
    """

    name = "mock"
    model = "rules-v1"

    def complete(self, prompt: Prompt) -> Completion:
        try:
            payload = json.loads(prompt.user)
        except ValueError:  # pragma: no cover - prompt is always built by us
            payload = {}
        payload = payload if isinstance(payload, dict) else {}
        language = str(payload.get("language", "uk"))
        if payload.get("task") == "optimize":
            return self._reply(prompt, rule_plan(payload))
        if payload.get("task") == "explain":
            return self._reply(prompt, rule_explain(payload))
        if payload.get("task") == "chat":
            return self._reply(prompt, rule_answer(payload))
        verdicts = []
        for candidate in prompt.candidates:
            risk, reason, confidence = _mock_verdict(candidate)
            if language == "uk":
                reason = _REASONS_UK.get(reason, reason)
            verdicts.append(
                {
                    "id": candidate.id,
                    "risk": risk.value,
                    "reason": reason,
                    "confidence": confidence,
                }
            )
        summary = (
            "Огляд завершено: правила безпеки мають пріоритет."
            if language == "uk"
            else "Review complete: the deterministic rules stay authoritative."
        )
        suggestions = (
            ["Перевірте елементи з позначкою «Переглянути» вручну."]
            if language == "uk"
            else ["Review the items marked Review manually."]
        )
        return self._reply(
            prompt, {"summary": summary, "verdicts": verdicts, "suggestions": suggestions}
        )

    def _reply(self, prompt: Prompt, body: object) -> Completion:
        text = json.dumps(body, ensure_ascii=False)
        return Completion(
            text=text,
            provider=self.name,
            model=self.model,
            prompt_tokens=max(1, len(prompt.user) // 4),
            completion_tokens=max(1, len(text) // 4),
            latency_ms=0,
        )
