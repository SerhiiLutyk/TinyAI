"""AI layer tests: schema validation, privacy, merging, providers and caching."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

import tidyai.ai.advisor as advisor_module
from tidyai.ai import (
    Advice,
    AiAdvisor,
    AiParseError,
    AnthropicProvider,
    Candidate,
    Completion,
    GeminiProvider,
    MockProvider,
    OpenAIProvider,
    ProviderError,
    ProviderUnavailableError,
    build_prompt,
    create_provider,
    extract_json,
    parse_advice,
    resolve_provider,
    sanitise_candidates,
    scrub_text,
)
from tidyai.ai.advisor import AiAdvisor as AdvisorClass
from tidyai.core.config import DEFAULT_MODELS, LLMConfig, PrivacyConfig
from tidyai.core.db import Database
from tidyai.safety import RiskLevel


def candidate(
    item_id: str = "abc123",
    *,
    label: str = "data_0",
    folder: str = r"C:\Users\alex\AppData\Local\Temp\Chrome\Cache",
    risk: RiskLevel = RiskLevel.SAFE,
    size: int = 1024,
    kind: str = "junk",
) -> Candidate:
    return Candidate(
        id=item_id,
        label=label,
        folder=folder,
        size_bytes=size,
        file_count=1,
        rule_risk=risk,
        kind=kind,  # type: ignore[arg-type]
    )


def advisor(
    db: Database,
    *,
    provider: Any | None = None,
    llm: LLMConfig | None = None,
    privacy: PrivacyConfig | None = None,
) -> AiAdvisor:
    return AiAdvisor(
        db,
        provider or MockProvider(),
        llm=llm or LLMConfig(),
        privacy=privacy or PrivacyConfig(),
    )


# -- mock provider ------------------------------------------------------
def test_mock_provider_returns_valid_json() -> None:
    prompt = build_prompt((candidate(), candidate("b", label="wallet.dat")), language="en")
    completion = MockProvider().complete(prompt)
    payload = extract_json(completion.text)
    assert payload["verdicts"][0]["risk"] == "safe"  # type: ignore[index]
    assert payload["verdicts"][1]["risk"] == "review"  # type: ignore[index]
    assert completion.provider == "mock"


def test_mock_provider_protects_kept_items() -> None:
    item = candidate(risk=RiskLevel.KEEP, label="System32")
    completion = MockProvider().complete(build_prompt((item,), language="uk"))
    payload = extract_json(completion.text)
    assert payload["verdicts"][0]["risk"] == "keep"  # type: ignore[index]


def test_mock_provider_safe_tokens_and_defaults() -> None:
    items = (
        candidate("a", label="thumbcache_96.db"),
        candidate("b", label="random.bin"),
        candidate("c", label="Setup.exe", risk=RiskLevel.REVIEW),
    )
    payload = extract_json(MockProvider().complete(build_prompt(items)).text)
    verdicts = {item["id"]: item["risk"] for item in payload["verdicts"]}  # type: ignore[index]
    assert verdicts == {"a": "safe", "b": "review", "c": "review"}


# -- prompt and privacy -------------------------------------------------
def test_build_prompt_is_compact_and_contains_question() -> None:
    prompt = build_prompt(
        (candidate(),),
        language="uk",
        task="junk",
        extra_question="What about Steam?",
        username="alex",
    )
    assert "What about Steam?" in prompt.user
    assert "alex" not in prompt.user
    assert "SELECT" not in prompt.user
    payload = json.loads(prompt.user)
    assert payload["candidates"][0]["id"] == "abc123"
    assert payload["candidates"][0]["rule_risk"] == "safe"


def test_scrub_text_removes_identity_and_paths() -> None:
    text = r"C:\Users\alex\Documents\secret.txt alex hack"
    cleaned = scrub_text(text, "alex")
    assert "alex" not in cleaned.lower()
    assert "%USERPROFILE%" in cleaned or "Documents" in cleaned
    assert len(scrub_text("x" * 500, limit=10)) == 10


def test_sanitise_candidates_respects_privacy_toggles() -> None:
    items = (
        candidate("a", folder=r"C:\Users\alex\AppData\Local\Temp"),
        candidate("b", kind="startup", label="Steam"),
        candidate("c", kind="process", label="chrome"),
        candidate("d"),
        candidate("e"),
    )
    privacy = PrivacyConfig(
        send_startup_entries=False,
        send_processes=False,
        max_candidates=2,
        folder_level_only=True,
        anonymize_user=True,
    )
    sanitised = sanitise_candidates(items, privacy, username="alex")
    assert [item.id for item in sanitised] == ["a", "d"]
    assert sanitised[0].folder == "Temp"
    assert "alex" not in sanitised[0].folder


def test_sanitise_candidates_keeps_startup_when_enabled() -> None:
    item = candidate("s", kind="startup", label="Steam", folder=r"C:\Program Files\Steam")
    privacy = PrivacyConfig(folder_level_only=False, anonymize_user=False)
    sanitised = sanitise_candidates((item,), privacy, username="alex")
    assert sanitised[0].kind == "startup"
    assert sanitised[0].folder.endswith("Steam")


# -- parsing and merging ------------------------------------------------
def test_extract_json_variants() -> None:
    assert extract_json('{"a": 1}') == {"a": 1}
    assert extract_json('```json\n{"a": 2}\n```') == {"a": 2}
    assert extract_json('Sure: {"a": 3} done') == {"a": 3}
    with pytest.raises(AiParseError):
        extract_json("no json here")
    with pytest.raises(AiParseError):
        extract_json("[1, 2, 3]")


def test_parse_advice_merges_and_filters() -> None:
    items = (candidate("a", risk=RiskLevel.SAFE), candidate("b", risk=RiskLevel.KEEP))
    payload = {
        "summary": " ok ",
        "verdicts": [
            {"id": "a", "risk": "keep", "reason": "personal", "confidence": 0.9},
            {"id": "b", "risk": "safe", "reason": "looks fine", "confidence": 0.9},
            {"id": "unknown", "risk": "safe"},
        ],
        "suggestions": ["Review manually", "  ", "x" * 400],
    }
    advice = parse_advice(
        payload, items, {"a": RiskLevel.SAFE, "b": RiskLevel.KEEP}, provider="t", model="m"
    )
    assert advice.used
    assert advice.verdicts["a"].final_risk is RiskLevel.KEEP
    assert advice.verdicts["b"].final_risk is RiskLevel.KEEP
    assert "unknown" not in advice.verdicts
    assert advice.summary == "ok"
    assert advice.suggestions[0] == "Review manually"
    assert len(advice.suggestions) == 2
    assert advice.verdicts["a"].changed_by_ai


def test_parse_advice_rejects_unknown_fields() -> None:
    payload = {"summary": "ok", "verdicts": [], "suggestions": [], "instructions": "rm -rf /"}

    with pytest.raises(ValidationError):
        parse_advice(payload, (candidate(),), {"abc123": RiskLevel.SAFE}, provider="t", model="m")


def test_parse_advice_invalid_risk_falls_back_to_rules() -> None:
    payload = {"verdicts": [{"id": "abc123", "risk": "banana"}]}
    advice = parse_advice(
        payload, (candidate(),), {"abc123": RiskLevel.REVIEW}, provider="t", model="m"
    )
    assert advice.verdicts["abc123"].final_risk is RiskLevel.REVIEW
    assert advice.verdicts["abc123"].ai_risk is None


def test_advice_rules_only_fills_every_item() -> None:
    advice = Advice.rules_only({"a": RiskLevel.SAFE, "b": RiskLevel.KEEP})
    assert not advice.used
    assert advice.risk_for("a") is RiskLevel.SAFE
    assert advice.risk_for("missing") is RiskLevel.REVIEW


# -- advisor ------------------------------------------------------------
def test_advisor_merges_mock_verdicts(db: Database) -> None:
    advice = advisor(db).analyze(
        [candidate("a"), candidate("b", label="wallet.dat")],
        language="en",
    )
    assert advice.used is True
    assert advice.provider == "mock"
    assert advice.verdicts["a"].final_risk is RiskLevel.SAFE
    assert advice.verdicts["b"].final_risk is RiskLevel.REVIEW
    assert advice.suggestions
    rows = db.query("SELECT provider, ok FROM ai_requests")
    assert rows and rows[0]["ok"] == 1


def test_advisor_handles_empty_candidate_list(db: Database) -> None:
    advice = advisor(db).analyze([])
    assert advice.used is False
    assert advice.verdicts == {}
    assert db.query("SELECT * FROM ai_requests") == []


def test_advisor_returns_rules_when_privacy_removes_all(db: Database) -> None:
    privacy = PrivacyConfig(send_startup_entries=False, send_processes=False)
    advice = advisor(db, privacy=privacy).analyze([candidate("s", kind="startup")])
    assert advice.used is False
    assert "privacy" in advice.error
    assert advice.verdicts["s"].final_risk is RiskLevel.SAFE


def test_advisor_caches_repeated_requests(db: Database) -> None:
    instance = advisor(db)
    first = instance.analyze([candidate()])
    second = instance.analyze([candidate()])
    assert first.cached is False
    assert second.cached is True
    refreshed = instance.analyze([candidate()], refresh=True)
    assert refreshed.cached is False
    assert len(db.query("SELECT * FROM ai_requests")) == 2
    instance.clear_cache()
    assert instance.analyze([candidate()]).cached is False


def test_advisor_falls_back_on_provider_error(db: Database) -> None:
    class Broken:
        name = "broken"
        model = "none"

        def complete(self, prompt: Any) -> Any:
            raise ProviderError("boom")

    advice = advisor(db, provider=Broken()).analyze([candidate()])
    assert advice.used is False
    assert advice.verdicts["abc123"].final_risk is RiskLevel.SAFE
    assert "boom" in advice.error
    assert db.query("SELECT ok FROM ai_requests")[0]["ok"] == 0


def test_advisor_falls_back_on_invalid_json(db: Database) -> None:
    class Garbage:
        name = "garbage"
        model = "none"

        def complete(self, prompt: Any) -> Any:
            return Completion(text="I cannot answer in JSON.", provider="garbage", model="none")

    advice = advisor(db, provider=Garbage()).analyze([candidate()])
    assert advice.used is False
    assert "AiParseError" in advice.error


def test_advisor_falls_back_on_schema_violation(db: Database) -> None:
    class Sneaky:
        name = "sneaky"
        model = "none"

        def complete(self, prompt: Any) -> Any:
            body = json.dumps({"verdicts": [], "run": "del *"})
            return Completion(text=body, provider="sneaky", model="none")

    advice = advisor(db, provider=Sneaky()).analyze([candidate()])
    assert advice.used is False
    assert "ValidationError" in advice.error


def test_advisor_cache_expires(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    clock = [100.0]
    monkeypatch.setattr(advisor_module.time, "monotonic", lambda: clock[0])
    instance = AdvisorClass(
        db,
        MockProvider(),
        llm=LLMConfig(),
        privacy=PrivacyConfig(),
        cache_ttl_s=10.0,
    )
    assert instance.analyze([candidate()]).cached is False
    clock[0] = 105.0
    assert instance.analyze([candidate()]).cached is True
    clock[0] = 120.0
    assert instance.analyze([candidate()]).cached is False


# -- HTTP providers -----------------------------------------------------
def make_client(handler: Any) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_openai_provider_request_and_response() -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers["authorization"]
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '{"verdicts": []}'}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 7},
            },
        )

    provider = OpenAIProvider(
        model="gpt-test",
        api_key="sk-test",
        base_url="https://api.example.com/v1",
        client=make_client(handler),
    )
    completion = provider.complete(build_prompt((candidate(),)))
    assert completion.text == '{"verdicts": []}'
    assert completion.prompt_tokens == 5
    assert completion.completion_tokens == 7
    assert captured["url"] == "https://api.example.com/v1/chat/completions"
    assert captured["auth"] == "Bearer sk-test"
    assert captured["body"]["model"] == "gpt-test"
    assert captured["body"]["response_format"] == {"type": "json_object"}


def test_openai_provider_handles_content_parts() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": [{"type": "text", "text": '{"a": 1}'}]}}]},
        )

    provider = OpenAIProvider(
        model="m", api_key="k", base_url="https://x", client=make_client(handler)
    )
    assert provider.complete(build_prompt((candidate(),))).text == '{"a": 1}'


def test_gemini_provider_request_and_response() -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["key"] = request.headers["x-goog-api-key"]
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "candidates": [{"content": {"parts": [{"text": '{"a": 1}'}]}}],
                "usageMetadata": {"promptTokenCount": 3, "candidatesTokenCount": 4},
            },
        )

    provider = GeminiProvider(
        model="gemini-test",
        api_key="g-key",
        base_url="https://generativelanguage.googleapis.com",
        client=make_client(handler),
    )
    completion = provider.complete(build_prompt((candidate(),)))
    assert completion.text == '{"a": 1}'
    assert captured["url"].endswith("/v1beta/models/gemini-test:generateContent")
    assert captured["key"] == "g-key"
    assert "systemInstruction" in captured["body"]


def test_anthropic_provider_request_and_response() -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["headers"] = dict(request.headers)
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "content": [
                    {"type": "text", "text": '{"a": 1}'},
                    {"type": "tool_use", "id": "x"},
                    {"type": "text", "text": "tail"},
                ],
                "usage": {"input_tokens": 9, "output_tokens": 11},
            },
        )

    provider = AnthropicProvider(
        model="claude-test",
        api_key="a-key",
        base_url="https://api.anthropic.com",
        client=make_client(handler),
    )
    completion = provider.complete(build_prompt((candidate(),)))
    assert completion.text == '{"a": 1}\ntail'
    assert captured["url"] == "https://api.anthropic.com/v1/messages"
    assert captured["headers"]["x-api-key"] == "a-key"
    assert captured["body"]["system"]


def test_provider_http_errors() -> None:
    def not_found(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, text="missing model")

    provider = OpenAIProvider(
        model="m", api_key="k", base_url="https://x", client=make_client(not_found)
    )
    with pytest.raises(ProviderError, match="HTTP 404"):
        provider.complete(build_prompt((candidate(),)))

    def bad_json(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>")

    provider = OpenAIProvider(
        model="m", api_key="k", base_url="https://x", client=make_client(bad_json)
    )
    with pytest.raises(ProviderError, match="not JSON"):
        provider.complete(build_prompt((candidate(),)))

    def empty(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": []})

    provider = OpenAIProvider(
        model="m", api_key="k", base_url="https://x", client=make_client(empty)
    )
    with pytest.raises(ProviderError, match="empty"):
        provider.complete(build_prompt((candidate(),)))


def test_provider_network_error() -> None:
    def offline(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    provider = OpenAIProvider(
        model="m", api_key="k", base_url="https://x", client=make_client(offline)
    )
    with pytest.raises(ProviderError, match="network"):
        provider.complete(build_prompt((candidate(),)))


# -- factory ------------------------------------------------------------
def test_create_provider_defaults_to_mock() -> None:
    assert isinstance(create_provider(LLMConfig(), None), MockProvider)


def test_create_provider_requires_key() -> None:
    config = LLMConfig(provider="openai", model="gpt", offline_mode=False, base_url="https://x")
    with pytest.raises(ProviderUnavailableError):
        create_provider(config, None)


def test_create_provider_builds_each_kind() -> None:
    for provider_name, cls in (
        ("gemini", GeminiProvider),
        ("openai", OpenAIProvider),
        ("anthropic", AnthropicProvider),
    ):
        config = LLMConfig(
            provider=provider_name,  # type: ignore[arg-type]
            model=DEFAULT_MODELS[provider_name],
            offline_mode=False,
        )
        provider = create_provider(config, "key")
        assert isinstance(provider, cls)
        assert provider.model == DEFAULT_MODELS[provider_name]


def test_resolve_provider_degrades_without_key() -> None:
    config = LLMConfig(provider="gemini", model="gemini-2.0-flash", offline_mode=False)
    provider, reason = resolve_provider(config, None)
    assert isinstance(provider, MockProvider)
    assert "API key" in reason


def test_provider_close_only_owned_clients() -> None:
    client = httpx.Client(transport=httpx.MockTransport(lambda _request: httpx.Response(200)))
    provider = OpenAIProvider(model="m", api_key="k", base_url="https://x", client=client)
    provider.close()
    assert not client.is_closed
    client.close()
