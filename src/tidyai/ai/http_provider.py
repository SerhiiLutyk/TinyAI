"""HTTP providers: Google Gemini, OpenAI-compatible and Anthropic Claude.

All three speak JSON over HTTPS and are wrapped in the same retry/timeout
policy.  Only the request/response shape differs.  The API key is supplied by
the caller (it comes from the OS credential store) and is never logged.
"""

from __future__ import annotations

import time
from typing import Any, cast

import httpx
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from tidyai.ai.base import (
    AiProvider,
    Completion,
    MockProvider,
    ProviderError,
    ProviderUnavailableError,
)
from tidyai.ai.local import OllamaProvider
from tidyai.ai.prompt import Prompt
from tidyai.core.config import DEFAULT_BASE_URLS, LLMConfig

_USER_AGENT = "TidyAI"
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_RETRYABLE = (httpx.TimeoutException, httpx.TransportError)


def _as_int(value: object) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return max(0, value)
    if isinstance(value, float):
        return max(0, int(value))
    return 0


def _dict(value: object) -> dict[str, Any]:
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def _list(value: object) -> list[Any]:
    return value if isinstance(value, list) else []


class _HttpProvider:
    """Shared HTTP plumbing.  Subclasses implement request/response mapping."""

    name = "http"
    path = ""
    _supports_json_mode = True

    def __init__(
        self,
        *,
        model: str,
        api_key: str,
        base_url: str,
        timeout_s: float = 45.0,
        temperature: float = 0.2,
        max_output_tokens: int = 2048,
        client: httpx.Client | None = None,
    ) -> None:
        self.model = model
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._temperature = temperature
        self._max_output_tokens = max_output_tokens
        self._client = client or httpx.Client(
            timeout=timeout_s,
            headers={"User-Agent": _USER_AGENT},
        )
        self._owns_client = client is None

    # -- transport ------------------------------------------------------
    @retry(
        retry=retry_if_exception_type(_RETRYABLE),
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=0.4, max=2.0),
        reraise=True,
    )
    def _send(
        self,
        path: str,
        payload: dict[str, Any],
        headers: dict[str, str],
    ) -> httpx.Response:
        return self._client.post(
            f"{self._base_url}{path}",
            json=payload,
            headers=headers,
        )

    def _post(
        self,
        path: str,
        payload: dict[str, Any],
        headers: dict[str, str],
    ) -> dict[str, Any]:
        try:
            response = self._send(path, payload, headers)
        except httpx.HTTPError as exc:
            raise ProviderError(f"{self.name}: network error ({type(exc).__name__})") from exc
        if response.status_code >= 400:
            body = response.text.strip().replace("\n", " ")[:160]
            raise ProviderError(f"{self.name}: HTTP {response.status_code}: {body}")
        try:
            data = response.json()
        except ValueError as exc:
            raise ProviderError(f"{self.name}: response was not JSON") from exc
        if not isinstance(data, dict):
            raise ProviderError(f"{self.name}: unexpected response shape")
        return cast(dict[str, Any], data)

    def _completion(
        self,
        text: str,
        *,
        prompt: Prompt,
        prompt_tokens: int,
        completion_tokens: int,
        started: float,
    ) -> Completion:
        if not text.strip():
            raise ProviderError(f"{self.name}: empty response")
        return Completion(
            text=text,
            provider=self.name,
            model=self.model,
            prompt_tokens=prompt_tokens or max(1, len(prompt.user) // 4),
            completion_tokens=completion_tokens or max(1, len(text) // 4),
            latency_ms=int((time.perf_counter() - started) * 1000),
        )

    def close(self) -> None:
        if self._owns_client:
            self._client.close()


class GeminiProvider(_HttpProvider):
    name = "gemini"

    def complete(self, prompt: Prompt) -> Completion:
        started = time.perf_counter()
        payload: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": prompt.system}]},
            "contents": [{"role": "user", "parts": [{"text": prompt.user}]}],
            "generationConfig": {
                "temperature": self._temperature,
                "maxOutputTokens": self._max_output_tokens,
                "responseMimeType": "application/json",
            },
        }
        data = self._post(
            f"/v1beta/models/{self.model}:generateContent",
            payload,
            {"x-goog-api-key": self._api_key},
        )
        text = ""
        candidates = _list(data.get("candidates"))
        if candidates:
            content = _dict(_dict(candidates[0]).get("content"))
            text = "\n".join(
                str(_dict(part).get("text", "")) for part in _list(content.get("parts"))
            )
        usage = _dict(data.get("usageMetadata"))
        return self._completion(
            text,
            prompt=prompt,
            prompt_tokens=_as_int(usage.get("promptTokenCount")),
            completion_tokens=_as_int(usage.get("candidatesTokenCount")),
            started=started,
        )


class OpenAIProvider(_HttpProvider):
    name = "openai"

    def _extra_options(self) -> dict[str, Any]:
        return {}

    def complete(self, prompt: Prompt) -> Completion:
        started = time.perf_counter()
        payload: dict[str, Any] = {
            "model": self.model,
            "temperature": self._temperature,
            "max_tokens": self._max_output_tokens,
            "messages": [
                {"role": "system", "content": prompt.system},
                {"role": "user", "content": prompt.user},
            ],
        }
        if self._supports_json_mode:
            payload["response_format"] = {"type": "json_object"}
        payload.update(self._extra_options())
        headers = {"Authorization": f"Bearer {self._api_key}"} if self._api_key else {}
        data = self._post("/chat/completions", payload, headers)
        text = ""
        choices = _list(data.get("choices"))
        if choices:
            message = _dict(_dict(choices[0]).get("message"))
            content = message.get("content")
            if isinstance(content, str):
                text = content
            else:
                text = "\n".join(str(_dict(part).get("text", "")) for part in _list(content))
        usage = _dict(data.get("usage"))
        return self._completion(
            text,
            prompt=prompt,
            prompt_tokens=_as_int(usage.get("prompt_tokens")),
            completion_tokens=_as_int(usage.get("completion_tokens")),
            started=started,
        )


class GroqProvider(OpenAIProvider):
    """Groq's OpenAI-compatible service.

    The free tier limits tokens per minute, so requests are kept small, and the
    reasoning models are asked for a short chain of thought.
    """

    name = "groq"
    candidate_limit = 25

    def _extra_options(self) -> dict[str, Any]:
        if "gpt-oss" not in self.model:
            return {}
        # Reasoning tokens count against the output budget.
        return {"reasoning_effort": "low", "max_tokens": max(self._max_output_tokens, 4096)}


class AnthropicProvider(_HttpProvider):
    name = "anthropic"

    def complete(self, prompt: Prompt) -> Completion:
        started = time.perf_counter()
        payload: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self._max_output_tokens,
            "system": prompt.system,
            "messages": [{"role": "user", "content": prompt.user}],
        }
        data = self._post(
            "/v1/messages",
            payload,
            {
                "x-api-key": self._api_key,
                "anthropic-version": "2023-06-01",
            },
        )
        text = "\n".join(
            str(_dict(block).get("text", ""))
            for block in _list(data.get("content"))
            if _dict(block).get("type") == "text"
        )
        usage = _dict(data.get("usage"))
        return self._completion(
            text,
            prompt=prompt,
            prompt_tokens=_as_int(usage.get("input_tokens")),
            completion_tokens=_as_int(usage.get("output_tokens")),
            started=started,
        )


def is_local_url(url: str) -> bool:
    """True for a model served from this machine (Ollama, LM Studio)."""
    try:
        host = httpx.URL(url).host
    except httpx.InvalidURL:
        return False
    return host in _LOCAL_HOSTS


def create_provider(
    config: LLMConfig,
    api_key: str | None,
    *,
    client: httpx.Client | None = None,
) -> AiProvider:
    """Build the configured provider or fall back to the offline mock.

    Falling back is a hard rule: an unavailable network must never prevent a
    cleanup, it only means the rule engine's verdicts are final.
    """
    base_url = config.base_url or DEFAULT_BASE_URLS.get(config.provider, "")
    local = config.provider in ("openai", "ollama") and is_local_url(base_url)
    if config.provider == "mock" or (config.offline_mode and not local):
        return MockProvider()
    if config.provider == "ollama":
        return OllamaProvider(
            model=config.model,
            base_url=base_url,
            timeout_s=config.timeout_s,
            temperature=config.temperature,
            client=client,
        )
    if not api_key and not local:
        raise ProviderUnavailableError(f"no API key stored for provider '{config.provider}'")
    if not base_url:
        raise ProviderUnavailableError(f"provider '{config.provider}' has no base URL")
    if config.provider == "gemini":
        return GeminiProvider(
            model=config.model,
            api_key=api_key or "",
            base_url=base_url,
            timeout_s=config.timeout_s,
            temperature=config.temperature,
            max_output_tokens=config.max_output_tokens,
            client=client,
        )
    if config.provider == "anthropic":
        return AnthropicProvider(
            model=config.model,
            api_key=api_key or "",
            base_url=base_url,
            timeout_s=config.timeout_s,
            temperature=config.temperature,
            max_output_tokens=config.max_output_tokens,
            client=client,
        )
    compatible = GroqProvider if config.provider == "groq" else OpenAIProvider
    return compatible(
        model=config.model,
        api_key=api_key or "",
        base_url=base_url,
        timeout_s=config.timeout_s,
        temperature=config.temperature,
        max_output_tokens=config.max_output_tokens,
        client=client,
    )


def resolve_provider(
    config: LLMConfig,
    api_key: str | None,
    *,
    client: httpx.Client | None = None,
) -> tuple[AiProvider, str]:
    """Return ``(provider, degraded_reason)``; never raises for missing keys.

    ``degraded_reason`` is non-empty when the configured provider could not be
    built and the deterministic mock is used instead.
    """
    try:
        return create_provider(config, api_key, client=client), ""
    except ProviderUnavailableError as exc:
        return MockProvider(), str(exc)
