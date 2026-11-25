"""Pydantic schemas for AI candidates, raw responses and merged advice.

The AI layer is deliberately narrow: it receives anonymised *candidates* and
returns a verdict per candidate id.  It never sees a filesystem handle, never
executes anything, and its output is validated by these models before the rest
of the application looks at it.  Unknown fields are rejected so a compromised or
hallucinating model cannot smuggle instructions into the app.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from tidyai.safety import RiskLevel

CandidateKind = Literal["junk", "startup", "process", "other"]


class Candidate(BaseModel):
    """One anonymised item offered to the model for a second opinion."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.:-]+$")
    label: str = Field(min_length=1, max_length=160)
    folder: str = Field(default="", max_length=160)
    size_bytes: int = Field(default=0, ge=0)
    file_count: int = Field(default=0, ge=0)
    rule_risk: RiskLevel = RiskLevel.REVIEW
    kind: CandidateKind = "junk"


class RawVerdict(BaseModel):
    """A single verdict as returned by the model (untrusted)."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=64)
    risk: str = Field(default="review", max_length=16)
    reason: str = Field(default="", max_length=300)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)


class RawAdvice(BaseModel):
    """The complete model response, validated before use."""

    model_config = ConfigDict(extra="forbid")

    summary: str = Field(default="", max_length=400)
    verdicts: list[RawVerdict] = Field(default_factory=list, max_length=500)
    suggestions: list[str] = Field(default_factory=list, max_length=10)


class Verdict(BaseModel):
    """Final verdict after merging the rule engine with the model."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    item_id: str
    final_risk: RiskLevel
    rule_risk: RiskLevel
    ai_risk: RiskLevel | None = None
    reason: str = ""
    confidence: float = 0.0

    @property
    def changed_by_ai(self) -> bool:
        return self.ai_risk is not None and self.ai_risk is not self.rule_risk


class Advice(BaseModel):
    """Result of one advisory request.

    ``used`` is ``False`` when the provider was unavailable, timed out or
    returned malformed data.  In that case ``verdicts`` still contains the rule
    engine's verdicts, so the UI can degrade without losing information.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    used: bool
    provider: str = "mock"
    model: str = ""
    summary: str = ""
    verdicts: dict[str, Verdict] = Field(default_factory=dict)
    suggestions: tuple[str, ...] = ()
    error: str = ""
    cached: bool = False
    latency_ms: int = 0

    def risk_for(self, item_id: str, fallback: RiskLevel = RiskLevel.REVIEW) -> RiskLevel:
        verdict = self.verdicts.get(item_id)
        return verdict.final_risk if verdict is not None else fallback

    @classmethod
    def rules_only(
        cls,
        rule_risks: dict[str, RiskLevel],
        *,
        error: str = "",
        provider: str = "mock",
        model: str = "",
    ) -> Advice:
        verdicts = {
            item_id: Verdict(
                item_id=item_id,
                final_risk=risk,
                rule_risk=risk,
                reason="",
            )
            for item_id, risk in rule_risks.items()
        }
        return cls(
            used=False,
            provider=provider,
            model=model,
            verdicts=verdicts,
            error=error,
        )
