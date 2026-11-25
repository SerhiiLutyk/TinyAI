"""Advisory orchestration: prompt → provider → validated, merged verdicts.

The advisor is the only place where model output becomes application data.  It
enforces the three invariants of the AI layer:

1. the provider never receives more than anonymised candidates;
2. its answer must match the strict schema and reference known candidate ids;
3. the merged risk can only become *more* conservative than the rule engine.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, TypeVar

from loguru import logger
from pydantic import ValidationError

from tidyai.ai.base import AiProvider, Completion, ProviderError
from tidyai.ai.models import Advice, Candidate, RawAdvice, Verdict
from tidyai.ai.plan import (
    Answer,
    ChatReply,
    FileAnswer,
    FileReply,
    Plan,
    PlanContext,
    build_chat_prompt,
    build_explain_prompt,
    build_plan_payload,
    build_plan_prompt,
    parse_plan,
    rule_answer,
    rule_explain,
    rule_plan,
)
from tidyai.ai.prompt import Prompt, build_prompt, sanitise_candidates, scrub_text
from tidyai.core.config import LLMConfig, PrivacyConfig
from tidyai.core.db import Database
from tidyai.safety import ActionType, RiskLevel, merge_verdict, parse_risk

_ResultT = TypeVar("_ResultT")
_CACHE_LIMIT = 64
_CACHE_TTL_S = 600.0
_FENCE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


class AiParseError(ValueError):
    """Raised when the provider's answer is not valid JSON or fails the schema."""


def extract_json(text: str) -> dict[str, object]:
    """Extract a JSON object from plain text, a fenced block or prose."""
    stripped = text.strip()
    candidates: list[str] = [stripped]
    match = _FENCE.search(stripped)
    if match:
        candidates.append(match.group(1))
    start, end = stripped.find("{"), stripped.rfind("}")
    if 0 <= start < end:
        candidates.append(stripped[start : end + 1])
    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            return {str(key): value for key, value in parsed.items()}
    raise AiParseError("model response did not contain a JSON object")


def parse_advice(
    payload: dict[str, object],
    candidates: Sequence[Candidate],
    rule_risks: dict[str, RiskLevel],
    *,
    provider: str,
    model: str,
) -> Advice:
    """Validate a raw payload and merge it with the rule-engine verdicts."""
    raw = RawAdvice.model_validate(payload)
    known = {candidate.id: candidate for candidate in candidates}
    merged: dict[str, Verdict] = {}
    for verdict in raw.verdicts:
        candidate = known.get(verdict.id)
        if candidate is None:
            continue
        ai_risk = parse_risk(verdict.risk)
        rule_risk = rule_risks.get(verdict.id, candidate.rule_risk)
        merged[verdict.id] = Verdict(
            item_id=verdict.id,
            rule_risk=rule_risk,
            ai_risk=ai_risk,
            final_risk=merge_verdict(rule_risk, ai_risk),
            reason=scrub_text(verdict.reason, limit=300),
            confidence=verdict.confidence,
        )
    verdicts = {
        item_id: merged.get(
            item_id,
            Verdict(item_id=item_id, rule_risk=risk, final_risk=risk),
        )
        for item_id, risk in rule_risks.items()
    }
    suggestions = tuple(
        text for text in (scrub_text(item, limit=200) for item in raw.suggestions) if text
    )
    return Advice(
        used=True,
        provider=provider,
        model=model,
        summary=scrub_text(raw.summary, limit=400),
        verdicts=verdicts,
        suggestions=suggestions[:10],
    )


@dataclass
class _CacheEntry:
    stored_at: float
    advice: Advice


class AiAdvisor:
    """Calls a provider with bounded retries and returns merged advice."""

    def __init__(
        self,
        db: Database,
        provider: AiProvider,
        *,
        llm: LLMConfig,
        privacy: PrivacyConfig,
        degraded_reason: str = "",
        cache_ttl_s: float = _CACHE_TTL_S,
    ) -> None:
        self.db = db
        self.provider = provider
        self.llm = llm
        self.privacy = privacy
        self.degraded_reason = degraded_reason
        self._cache_ttl_s = max(0.0, cache_ttl_s)
        self._cache: OrderedDict[str, _CacheEntry] = OrderedDict()

    # ------------------------------------------------------------------
    @property
    def offline(self) -> bool:
        """True when a request never leaves this machine."""
        return self.provider.name == "mock" or bool(getattr(self.provider, "local", False))

    def _review_privacy(self) -> PrivacyConfig:
        limit = getattr(self.provider, "candidate_limit", None)
        if limit is None or limit >= self.privacy.max_candidates:
            return self.privacy
        return self.privacy.model_copy(update={"max_candidates": limit})

    def analyze(
        self,
        candidates: Sequence[Candidate],
        *,
        language: str = "uk",
        task: str = "junk",
        question: str = "",
        refresh: bool = False,
    ) -> Advice:
        rule_risks = {candidate.id: candidate.rule_risk for candidate in candidates}
        if not candidates:
            return Advice.rules_only(rule_risks, provider=self.provider.name)

        sanitised = sanitise_candidates(candidates, self._review_privacy())
        if not sanitised:
            return Advice.rules_only(
                rule_risks,
                error="privacy filters removed every candidate",
                provider=self.provider.name,
            )

        prompt = build_prompt(
            sanitised,
            language=language,
            task=task,
            extra_question=question,
        )
        request_hash = self._hash(prompt)
        if not refresh:
            cached = self._cache_lookup(request_hash)
            if cached is not None:
                return cached.model_copy(update={"cached": True})

        try:
            completion = self.provider.complete(prompt)
        except ProviderError as exc:
            return self._failure(rule_risks, str(exc), request_hash)
        except Exception as exc:  # pragma: no cover - defensive
            logger.exception("AI provider raised an unexpected error")
            return self._failure(rule_risks, type(exc).__name__, request_hash)

        self._record(completion, request_hash, ok=True, error="")
        try:
            advice = self._parse(completion, sanitised, rule_risks)
        except (AiParseError, ValidationError) as exc:
            # One repair attempt with the offending answer echoed back.  A
            # second failure degrades to the rule engine; we never loop.
            repair = self._repair_prompt(prompt, completion.text)
            try:
                retry = self.provider.complete(repair)
            except ProviderError as retry_exc:
                return self._failure(rule_risks, str(retry_exc), request_hash)
            except Exception as retry_exc:  # pragma: no cover - defensive
                logger.exception("AI provider raised an unexpected error")
                return self._failure(rule_risks, type(retry_exc).__name__, request_hash)
            self._record(retry, request_hash, ok=True, error="repair")
            try:
                advice = self._parse(retry, sanitised, rule_risks)
            except (AiParseError, ValidationError):
                return self._failure(
                    rule_risks,
                    f"{type(exc).__name__}: {exc}",
                    request_hash,
                )
        advice = advice.model_copy(update={"latency_ms": completion.latency_ms})
        self._cache_store(request_hash, advice)
        return advice

    def preview(
        self,
        candidates: Sequence[Candidate],
        *,
        language: str = "uk",
        task: str = "junk",
        question: str = "",
    ) -> Prompt | None:
        """Return the exact prompt :meth:`analyze` would send, or ``None``.

        ``None`` means the privacy filters removed every candidate, so nothing
        would leave the machine.  The payload is deterministic, therefore the
        prompt rendered here is byte-identical to the one actually sent.
        """
        sanitised = sanitise_candidates(candidates, self._review_privacy())
        if not sanitised:
            return None
        return build_prompt(
            sanitised,
            language=language,
            task=task,
            extra_question=question,
        )

    def clear_cache(self) -> None:
        self._cache.clear()

    # -- optimizer and chat ---------------------------------------------
    def preview_plan(self, context: PlanContext, *, language: str = "uk") -> Prompt:
        return build_plan_prompt(context, self.privacy, language=language)

    def plan(self, context: PlanContext, *, language: str = "uk") -> Plan:
        """Ask for optimizer actions; fall back to the offline rules."""
        prompt = build_plan_prompt(context, self.privacy, language=language)
        result, error = self._ask(
            prompt,
            lambda done: parse_plan(extract_json(done.text), provider=done.provider),
        )
        payload = build_plan_payload(context, self.privacy, language=language)
        if result is not None:
            if not getattr(self.provider, "local", False):
                return result
            # Small local models often miss obvious steps, so the rule plan is
            # appended.  Duplicates are merged later; every action is validated.
            rules = parse_plan(rule_plan(payload), provider="rules").actions
            if context.goal:
                # With a stated wish ("keep Discord") the rules must not add
                # startup changes the model deliberately left out.
                wanted = (ActionType.APPLY_TWEAK, ActionType.SET_POWER_PLAN)
                rules = tuple(action for action in rules if action.type in wanted)
            return replace(result, actions=result.actions + rules)
        fallback = parse_plan(rule_plan(payload), provider="rules")
        return replace(fallback, used_ai=False, error=error)

    def ask(self, question: str, context: Mapping[str, Any], *, language: str = "uk") -> Answer:
        """Answer a free-form question.  The reply is text and nothing else."""
        prompt = build_chat_prompt(question, context, language=language)
        result, error = self._ask(
            prompt,
            lambda done: Answer(
                text=ChatReply.model_validate(extract_json(done.text)).answer,
                used_ai=True,
                provider=done.provider,
            ),
        )
        if result is not None:
            return result
        payload = {"question": question, "context": dict(context), "language": language}
        return Answer(text=rule_answer(payload)["answer"], provider="rules", error=error)

    def explain(
        self,
        item: Mapping[str, Any],
        question: str,
        *,
        history: Sequence[tuple[str, str]] = (),
        language: str = "uk",
    ) -> FileAnswer:
        """Explain one file.  The verdict can only be stricter than the rules."""
        prompt = build_explain_prompt(item, question, history=history, language=language)
        rule_risk = parse_risk(str(item.get("rule_verdict", ""))) or RiskLevel.KEEP

        def parse(done: Completion) -> FileAnswer:
            reply = FileReply.model_validate(extract_json(done.text))
            ai_risk = parse_risk(reply.verdict) or RiskLevel.KEEP
            return FileAnswer(
                text=reply.answer,
                risk=merge_verdict(rule_risk, ai_risk).value,
                used_ai=True,
                provider=done.provider,
            )

        result, error = self._ask(prompt, parse)
        if result is not None:
            return result
        fallback = rule_explain({"language": language, "item": dict(item)})
        return FileAnswer(
            text=fallback["answer"], risk=rule_risk.value, provider="rules", error=error
        )

    def _ask(
        self,
        prompt: Prompt,
        parse: Callable[[Completion], _ResultT],
    ) -> tuple[_ResultT | None, str]:
        """One request plus at most one repair attempt.  Never raises."""
        request_hash = self._hash(prompt)
        attempt = prompt
        error = ""
        for number in range(2):
            try:
                completion = self.provider.complete(attempt)
            except ProviderError as exc:
                error = scrub_text(str(exc), limit=300)
                break
            except Exception as exc:  # pragma: no cover - defensive
                logger.exception("AI provider raised an unexpected error")
                error = type(exc).__name__
                break
            self._record(completion, request_hash, ok=True, error="repair" if number else "")
            try:
                return parse(completion), ""
            except (AiParseError, ValidationError) as exc:
                error = type(exc).__name__
                attempt = self._repair_prompt(prompt, completion.text)
        logger.warning("AI answer unavailable: {}", error)
        self._record(None, request_hash, ok=False, error=error)
        return None, error

    def _hash(self, prompt: Prompt) -> str:
        material = f"{self.provider.name}|{self.provider.model}|{prompt.system}|{prompt.user}"
        return hashlib.sha256(material.encode()).hexdigest()

    # ------------------------------------------------------------------
    def _parse(
        self,
        completion: Completion,
        candidates: Sequence[Candidate],
        rule_risks: dict[str, RiskLevel],
    ) -> Advice:
        payload = extract_json(completion.text)
        return parse_advice(
            payload,
            candidates,
            rule_risks,
            provider=completion.provider,
            model=completion.model,
        )

    @staticmethod
    def _repair_prompt(prompt: Prompt, invalid: str) -> Prompt:
        excerpt = scrub_text(invalid, limit=1200)
        return replace(
            prompt,
            system=(
                prompt.system + "\n\nYour previous answer was rejected by the schema validator. "
                "Return the corrected answer as a single JSON object and nothing else."
            ),
            user=(
                prompt.user
                + '\n\nRejected answer:\n"""\n'
                + excerpt
                + '\n"""\nReturn only the JSON object that matches the schema.'
            ),
        )

    def _failure(
        self,
        rule_risks: dict[str, RiskLevel],
        message: str,
        request_hash: str,
        *,
        recorded: bool = False,
    ) -> Advice:
        error = scrub_text(message, limit=300)
        logger.warning("AI advice unavailable: {}", error)
        if not recorded:
            self._record(None, request_hash, ok=False, error=error)
        return Advice.rules_only(
            rule_risks,
            error=error,
            provider=self.provider.name,
            model=self.provider.model,
        )

    def _record(
        self,
        completion: Completion | None,
        request_hash: str,
        *,
        ok: bool,
        error: str,
    ) -> None:
        try:
            self.db.add_ai_request(
                provider=self.provider.name,
                model=self.provider.model,
                request_hash=request_hash,
                prompt_tokens=completion.prompt_tokens if completion else 0,
                completion_tokens=completion.completion_tokens if completion else 0,
                latency_ms=completion.latency_ms if completion else 0,
                ok=ok,
                error=error,
            )
        except Exception:  # pragma: no cover - telemetry must not break advice
            logger.exception("Could not persist AI telemetry")

    def _cache_lookup(self, key: str) -> Advice | None:
        entry = self._cache.get(key)
        if entry is None:
            return None
        if self._cache_ttl_s and time.monotonic() - entry.stored_at > self._cache_ttl_s:
            self._cache.pop(key, None)
            return None
        self._cache.move_to_end(key)
        return entry.advice

    def _cache_store(self, key: str, advice: Advice) -> None:
        self._cache[key] = _CacheEntry(stored_at=time.monotonic(), advice=advice)
        self._cache.move_to_end(key)
        while len(self._cache) > _CACHE_LIMIT:
            self._cache.popitem(last=False)
