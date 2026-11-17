"""Verdict merging — the AI can only make decisions more conservative.

Rule engine verdicts are authoritative for anything that is "keep".  The final
risk is ``max(rule, ai)`` on the Safe < Review < Keep scale.  Missing or invalid
AI verdicts therefore never *lower* risk.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from tidyai.safety.models import RiskLevel, most_conservative, parse_risk


def merge_verdict(rule: RiskLevel | str, ai: RiskLevel | str | None) -> RiskLevel:
    rule_level = parse_risk(rule) or RiskLevel.REVIEW
    ai_level = parse_risk(ai)
    return most_conservative(rule_level, ai_level)


def merge_verdict_map(
    rule_verdicts: Mapping[str, RiskLevel | str],
    ai_verdicts: Mapping[str, RiskLevel | str | None],
) -> dict[str, RiskLevel]:
    merged: dict[str, RiskLevel] = {}
    for candidate_id, rule in rule_verdicts.items():
        merged[candidate_id] = merge_verdict(rule, ai_verdicts.get(candidate_id))
    return merged


def is_selectable(risk: RiskLevel | str) -> bool:
    """Only Safe items are pre-selected; Review/Keep need a human decision."""
    return (parse_risk(risk) or RiskLevel.REVIEW) is RiskLevel.SAFE


def needs_attention(risks: Iterable[RiskLevel | str]) -> bool:
    return any((parse_risk(risk) or RiskLevel.REVIEW) is not RiskLevel.SAFE for risk in risks)


def summarize_risks(risks: Iterable[RiskLevel | str]) -> dict[str, int]:
    counts = {"safe": 0, "review": 0, "keep": 0}
    for risk in risks:
        level = parse_risk(risk) or RiskLevel.REVIEW
        counts[level.value] += 1
    return counts
