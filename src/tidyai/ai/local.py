"""Local neural model through Ollama: no GPU, API key or internet required to use.

Ollama runs on the graphics card when there is a suitable one and on the
processor otherwise, so TidyAI only has to pick a model that fits the machine.
The model is optional: when the server is not running the advisor falls back to
the deterministic rules, exactly like any other unavailable provider.
"""

from __future__ import annotations

import copy
import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

import httpx

from tidyai.ai.base import Completion, ProviderError
from tidyai.ai.prompt import Prompt

DEFAULT_URL = "http://127.0.0.1:11434"
DOWNLOAD_PAGE = "https://ollama.com/download"
_MIN_TIMEOUT_S = 240.0  # a processor-only machine answers slowly
_CONTEXT_TOKENS = 8192
_MAX_OUTPUT_TOKENS = 4096


# -- choosing a model ---------------------------------------------------------
@dataclass(frozen=True)
class ModelChoice:
    name: str
    download_gb: float
    runs_on: str  # "gpu" or "cpu"


def recommend_model(ram_bytes: int, vram_mb: int = 0) -> ModelChoice:
    """Pick a model that will actually be usable on this hardware.

    Without a graphics card (``vram_mb == 0``) only small models are offered:
    they answer on the processor in reasonable time.
    """
    ram_gb = ram_bytes / 1024**3
    if vram_mb >= 10_000:
        return ModelChoice("gemma3:12b", 8.1, "gpu")
    if vram_mb >= 5_000:
        return ModelChoice("gemma3:4b", 3.3, "gpu")
    if ram_gb >= 14:
        return ModelChoice("gemma3:4b", 3.3, "cpu")
    return ModelChoice("gemma3:1b", 0.8, "cpu")


# -- structured output --------------------------------------------------------
_STRING = {"type": "string"}


def _object(properties: Mapping[str, Any]) -> dict[str, Any]:
    return {"type": "object", "properties": dict(properties), "required": list(properties)}


_SCHEMAS: dict[str, dict[str, Any]] = {
    "review": _object(
        {
            "summary": _STRING,
            "verdicts": {
                "type": "array",
                "items": _object(
                    {
                        "id": _STRING,
                        "risk": {"type": "string", "enum": ["safe", "review", "keep"]},
                        "reason": _STRING,
                        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                    }
                ),
            },
            "suggestions": {"type": "array", "items": _STRING},
        }
    ),
    "optimize": _object(
        {
            "summary": _STRING,
            "actions": {
                "type": "array",
                "items": _object(
                    {
                        "type": {
                            "type": "string",
                            "enum": [
                                "disable_startup_entry",
                                "set_power_plan",
                                "clear_category",
                                "apply_tweak",
                                "suggest_manual",
                            ],
                        },
                        "target_id": _STRING,
                        "params": {
                            "type": "object",
                            "properties": {"guid": _STRING, "text": _STRING},
                        },
                        "reason": _STRING,
                    }
                ),
            },
        }
    ),
    "chat": _object({"answer": _STRING}),
    "explain": _object(
        {"answer": _STRING, "verdict": {"type": "string", "enum": ["safe", "review", "keep"]}}
    ),
}


def _data(prompt: Prompt) -> dict[str, Any]:
    try:
        # A repair prompt appends text after the JSON data block.
        payload, _ = json.JSONDecoder().raw_decode(prompt.user)
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}


def schema_for(prompt: Prompt) -> dict[str, Any]:
    """The JSON schema Ollama must follow; the answer is still validated again."""
    data = _data(prompt)
    schema = _SCHEMAS.get(str(data.get("task", "")), _SCHEMAS["review"])
    candidates = data.get("candidates")
    if schema is not _SCHEMAS["review"] or not isinstance(candidates, list):
        return schema
    # Small models tend to stop early: require one verdict per candidate.
    schema = copy.deepcopy(schema)
    count = len(candidates)
    schema["properties"]["verdicts"].update(minItems=count, maxItems=count)
    return schema


def system_for(prompt: Prompt) -> str:
    """Small models copy the English examples unless the language is restated."""
    language = "Ukrainian" if _data(prompt).get("language", "uk") == "uk" else "English"
    reminder = (
        "IMPORTANT: write every human-readable value "
        f'("summary", "reason", "suggestions", "answer", "text") in {language}. '
        "The examples above are in English only to show the format."
    )
    return "\n\n".join((prompt.system, reminder))


# -- provider -----------------------------------------------------------------
class OllamaProvider:
    name = "ollama"
    #: Nothing leaves the machine.
    local = True
    #: Small batches keep processor-only answers fast and within the context.
    candidate_limit = 25

    def __init__(
        self,
        *,
        model: str,
        base_url: str = DEFAULT_URL,
        timeout_s: float = _MIN_TIMEOUT_S,
        temperature: float = 0.2,
        client: httpx.Client | None = None,
    ) -> None:
        self.model = model
        self._base_url = base_url.rstrip("/")
        self._temperature = temperature
        self._owns_client = client is None
        # ``trust_env=False``: a system proxy must never see localhost traffic.
        self._client = client or httpx.Client(
            timeout=max(timeout_s, _MIN_TIMEOUT_S), trust_env=False
        )

    def complete(self, prompt: Prompt) -> Completion:
        started = time.perf_counter()
        payload = {
            "model": self.model,
            "stream": False,
            "format": schema_for(prompt),
            "messages": [
                {"role": "system", "content": system_for(prompt)},
                {"role": "user", "content": prompt.user},
            ],
            "options": {
                "temperature": self._temperature,
                "num_ctx": _CONTEXT_TOKENS,
                "num_predict": _MAX_OUTPUT_TOKENS,
            },
        }
        # No retries: repeating a slow local generation only wastes minutes.
        try:
            response = self._client.post(f"{self._base_url}/api/chat", json=payload)
        except httpx.HTTPError as exc:
            raise ProviderError(f"ollama: not reachable ({type(exc).__name__})") from exc
        if response.status_code == 404:
            raise ProviderError(f"ollama: model '{self.model}' is not downloaded")
        if response.status_code >= 400:
            raise ProviderError(f"ollama: HTTP {response.status_code}")
        try:
            data = response.json()
            text = str(data["message"]["content"])
        except (ValueError, KeyError, TypeError) as exc:
            raise ProviderError("ollama: unexpected response") from exc
        if not text.strip():
            raise ProviderError("ollama: empty response")
        return Completion(
            text=text,
            provider=self.name,
            model=self.model,
            prompt_tokens=int(data.get("prompt_eval_count") or 0),
            completion_tokens=int(data.get("eval_count") or 0),
            latency_ms=int((time.perf_counter() - started) * 1000),
        )

    def close(self) -> None:
        if self._owns_client:
            self._client.close()


# -- server management ---------------------------------------------------------
@dataclass(frozen=True)
class LocalStatus:
    running: bool
    models: tuple[str, ...] = ()

    def has(self, model: str) -> bool:
        wanted = model if ":" in model else f"{model}:latest"
        return wanted in self.models


@dataclass(frozen=True)
class PullProgress:
    status: str
    completed: int = 0
    total: int = 0


class OllamaServer:
    """Ask the local server what is installed and download models on request."""

    def __init__(self, base_url: str = DEFAULT_URL, *, client: httpx.Client | None = None) -> None:
        self._base_url = base_url.rstrip("/")
        self._client = client or httpx.Client(timeout=5.0, trust_env=False)

    def status(self) -> LocalStatus:
        """Never raises: "not running" is a normal state."""
        try:
            response = self._client.get(f"{self._base_url}/api/tags")
            response.raise_for_status()
            rows = response.json().get("models", [])
            names = tuple(sorted(str(row["name"]) for row in rows))
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
            return LocalStatus(running=False)
        return LocalStatus(running=True, models=names)

    def pull(
        self,
        model: str,
        *,
        progress: Callable[[PullProgress], None] | None = None,
        should_stop: Callable[[], bool] = lambda: False,
    ) -> bool:
        """Download a model.  ``False`` when stopped; raises on failure."""
        try:
            with self._client.stream(
                "POST",
                f"{self._base_url}/api/pull",
                json={"model": model, "stream": True},
                timeout=httpx.Timeout(10.0, read=300.0),
            ) as response:
                if response.status_code >= 400:
                    raise ProviderError(f"ollama: HTTP {response.status_code}")
                last = ""
                for line in response.iter_lines():
                    if should_stop():
                        return False
                    if not line.strip():
                        continue
                    row = json.loads(line)
                    if row.get("error"):
                        raise ProviderError(f"ollama: {str(row['error'])[:200]}")
                    last = str(row.get("status", ""))
                    if progress is not None:
                        progress(
                            PullProgress(
                                last,
                                int(row.get("completed") or 0),
                                int(row.get("total") or 0),
                            )
                        )
        except (httpx.HTTPError, ValueError) as exc:
            raise ProviderError(f"ollama: download failed ({type(exc).__name__})") from exc
        if last != "success":
            raise ProviderError("ollama: download ended unexpectedly")
        return True
