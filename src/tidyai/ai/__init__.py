"""AI advice layer: candidates in, validated verdicts out.

The public surface is intentionally small: build a provider from configuration,
wrap it in :class:`AiAdvisor`, and call :meth:`AiAdvisor.analyze`.  Nothing in
this package can execute an action or bypass the safety layer.
"""

from __future__ import annotations

from tidyai.ai.advisor import AiAdvisor, AiParseError, extract_json, parse_advice
from tidyai.ai.base import (
    AiProvider,
    Completion,
    MockProvider,
    ProviderError,
    ProviderUnavailableError,
)
from tidyai.ai.http_provider import (
    AnthropicProvider,
    GeminiProvider,
    GroqProvider,
    OpenAIProvider,
    create_provider,
    resolve_provider,
)
from tidyai.ai.local import (
    LocalStatus,
    ModelChoice,
    OllamaProvider,
    OllamaServer,
    recommend_model,
)
from tidyai.ai.models import Advice, Candidate, RawAdvice, RawVerdict, Verdict
from tidyai.ai.plan import (
    Answer,
    OptimizeMode,
    Plan,
    PlanContext,
    ProcessFact,
    StartupFact,
    TweakFact,
)
from tidyai.ai.prompt import (
    Prompt,
    build_payload,
    build_prompt,
    sanitise_candidates,
    scrub_text,
)

__all__ = [
    "Advice",
    "AiAdvisor",
    "AiParseError",
    "AiProvider",
    "Answer",
    "AnthropicProvider",
    "Candidate",
    "Completion",
    "GeminiProvider",
    "GroqProvider",
    "LocalStatus",
    "MockProvider",
    "ModelChoice",
    "OllamaProvider",
    "OllamaServer",
    "OpenAIProvider",
    "OptimizeMode",
    "Plan",
    "PlanContext",
    "ProcessFact",
    "Prompt",
    "ProviderError",
    "ProviderUnavailableError",
    "RawAdvice",
    "RawVerdict",
    "StartupFact",
    "TweakFact",
    "Verdict",
    "build_payload",
    "build_prompt",
    "create_provider",
    "extract_json",
    "parse_advice",
    "recommend_model",
    "resolve_provider",
    "sanitise_candidates",
    "scrub_text",
]
