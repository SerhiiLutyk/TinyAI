"""Application settings: validated, persisted and secret-aware.

Settings are stored as JSON in ``%APPDATA%/TidyAI/config.json``.  API keys are
*never* written to that file; they are delegated to a :class:`SecretStore`
(Windows Credential Manager through ``keyring`` in production).
"""

from __future__ import annotations

import json
import os
import tempfile
from contextlib import suppress
from pathlib import Path
from typing import Any, Literal, Protocol

import keyring
from loguru import logger
from pydantic import BaseModel, ConfigDict, Field, field_validator

from tidyai.core import paths

ThemeName = Literal["dark", "light", "system"]
LanguageCode = Literal["uk", "en"]
ProviderName = Literal["mock", "ollama", "groq", "gemini", "openai", "anthropic"]

PROVIDER_LABELS: dict[str, str] = {
    "mock": "Mock (offline, rule-based)",
    "ollama": "Ollama (local model on this PC)",
    "groq": "Groq",
    "gemini": "Google Gemini",
    "openai": "OpenAI / OpenRouter / LM Studio",
    "anthropic": "Anthropic Claude",
}

DEFAULT_MODELS: dict[str, str] = {
    "mock": "rules-v1",
    "ollama": "gemma3:4b",
    "groq": "openai/gpt-oss-120b",
    "gemini": "gemini-flash-latest",
    "openai": "gpt-4o-mini",
    "anthropic": "claude-haiku-5-5",
}

DEFAULT_BASE_URLS: dict[str, str] = {
    "ollama": "http://127.0.0.1:11434",
    "groq": "https://api.groq.com/openai/v1",
    "gemini": "https://generativelanguage.googleapis.com",
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com",
    "mock": "",
}


#: Version 2 turned the request preview off by default.
CONFIG_VERSION = 2


class LLMConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    provider: ProviderName = "mock"
    model: str = "rules-v1"
    base_url: str = ""
    timeout_s: float = Field(default=45.0, ge=5.0, le=300.0)
    temperature: float = Field(default=0.2, ge=0.0, le=1.0)
    max_output_tokens: int = Field(default=2048, ge=256, le=16384)
    always_preview: bool = False
    offline_mode: bool = True

    @field_validator("base_url")
    @classmethod
    def _strip_url(cls, value: str) -> str:
        return value.strip().rstrip("/")


class PrivacyConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    anonymize_user: bool = True
    folder_level_only: bool = True
    send_startup_entries: bool = True
    send_processes: bool = True
    max_candidates: int = Field(default=80, ge=1, le=500)


class SafetyConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    permanent_delete: bool = False
    extra_allowlist_roots: list[str] = Field(default_factory=list)
    large_file_roots: list[str] = Field(default_factory=list)
    duplicate_roots: list[str] = Field(default_factory=list)
    large_file_min_mb: int = Field(default=500, ge=10, le=100_000)
    large_file_min_age_days: int = Field(default=30, ge=0, le=3650)
    require_restore_point: bool = True
    allow_low_risk_actions: bool = True


class ScanConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    max_results_per_category: int = Field(default=5000, ge=10, le=200_000)
    timeout_per_category_s: float = Field(default=20.0, ge=1.0, le=300.0)
    enabled_categories: dict[str, bool] = Field(default_factory=dict)


class UIConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    theme: ThemeName = "dark"
    accent_color: str = "#3B82F6"
    language: LanguageCode = "uk"
    animations: bool = True
    start_page: str = "dashboard"
    #: The "first steps" card on the dashboard was dismissed.
    welcome_done: bool = False
    #: ``x,y,width,height,maximised`` from the last session.
    window_geometry: str = ""

    @field_validator("accent_color")
    @classmethod
    def _hex_color(cls, value: str) -> str:
        text = value.strip()
        if not (text.startswith("#") and len(text) == 7):
            return "#0FA3A3"
        try:
            int(text[1:], 16)
        except ValueError:
            return "#0FA3A3"
        return text.upper()


class MemoryConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    regions: list[str] = Field(
        default_factory=lambda: [
            "working_set",
            "system_cache",
            "volume_cache",
            "standby_low",
            "registry",
            "combine",
        ]
    )
    #: Ask before a manual run that includes areas which can freeze the PC.
    confirm_risky: bool = True
    #: Let automatic runs and the hotkey use those areas too.
    auto_risky: bool = False
    auto_threshold: bool = False
    threshold_percent: int = Field(default=90, ge=50, le=99)
    auto_interval: bool = False
    interval_minutes: int = Field(default=30, ge=5, le=720)
    tray_icon: bool = False
    close_to_tray: bool = False
    minimize_to_tray: bool = False
    #: Ask Windows for administrator rights at every start.
    start_elevated: bool = False
    notify: bool = True
    hotkey: bool = False


class MLConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    #: Let the locally trained model add its (only stricter) opinion.
    enabled: bool = False


class AppConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    version: int = CONFIG_VERSION
    llm: LLMConfig = Field(default_factory=LLMConfig)
    privacy: PrivacyConfig = Field(default_factory=PrivacyConfig)
    safety: SafetyConfig = Field(default_factory=SafetyConfig)
    scan: ScanConfig = Field(default_factory=ScanConfig)
    ui: UIConfig = Field(default_factory=UIConfig)
    memory: MemoryConfig = Field(default_factory=MemoryConfig)
    ml: MLConfig = Field(default_factory=MLConfig)


class SecretStore(Protocol):
    def get(self, name: str) -> str | None: ...
    def set(self, name: str, value: str) -> None: ...
    def delete(self, name: str) -> None: ...


class KeyringSecretStore:
    """Uses the operating system credential vault (Windows Credential Manager)."""

    SERVICE = "TidyAI"

    def __init__(self, service: str = SERVICE) -> None:
        self._service = service

    def get(self, name: str) -> str | None:
        try:
            return keyring.get_password(self._service, name)
        except Exception as exc:  # pragma: no cover - depends on OS vault
            logger.warning("Keyring read failed for {}: {}", name, type(exc).__name__)
            return None

    def set(self, name: str, value: str) -> None:
        keyring.set_password(self._service, name, value)

    def delete(self, name: str) -> None:
        with suppress(Exception):  # pragma: no cover - missing entries raise
            keyring.delete_password(self._service, name)


class InMemorySecretStore:
    """Deterministic secret store for tests and headless environments."""

    def __init__(self, initial: dict[str, str] | None = None) -> None:
        self._values: dict[str, str] = dict(initial or {})

    def get(self, name: str) -> str | None:
        return self._values.get(name)

    def set(self, name: str, value: str) -> None:
        self._values[name] = value

    def delete(self, name: str) -> None:
        self._values.pop(name, None)


def default_config() -> AppConfig:
    """Default configuration with Downloads as the large-file search root."""
    config = AppConfig()
    downloads = str(paths.default_downloads_dir())
    config.safety.large_file_roots = [downloads]
    config.safety.duplicate_roots = [downloads]
    env_provider = os.environ.get("TIDYAI_PROVIDER")
    if env_provider in DEFAULT_MODELS:
        config.llm.provider = env_provider  # type: ignore[assignment]
        config.llm.model = DEFAULT_MODELS[env_provider]
        config.llm.base_url = DEFAULT_BASE_URLS[env_provider]
        config.llm.offline_mode = env_provider == "mock"
    if os.environ.get("TIDYAI_OFFLINE") == "1":
        config.llm.provider = "mock"
        config.llm.model = DEFAULT_MODELS["mock"]
        config.llm.offline_mode = True
    return config


class ConfigStore:
    """Loads, validates and saves :class:`AppConfig`."""

    def __init__(
        self,
        path: Path | None = None,
        secrets: SecretStore | None = None,
    ) -> None:
        self.path = path or paths.config_file()
        self.secrets: SecretStore = secrets or KeyringSecretStore()
        self._config: AppConfig = default_config()

    @property
    def config(self) -> AppConfig:
        return self._config

    def load(self) -> AppConfig:
        if not self.path.exists():
            self._config = default_config()
            return self._config
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            self._config = merge_with_defaults(raw)
        except (OSError, ValueError) as exc:
            logger.warning("Invalid config at {} ({}); using defaults", self.path, exc)
            self._config = default_config()
        return self._config

    def save(self, config: AppConfig | None = None) -> None:
        if config is not None:
            self._config = config
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = self._config.model_dump(mode="json")
        handle, tmp_name = tempfile.mkstemp(
            prefix="config-", suffix=".json", dir=str(self.path.parent)
        )
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                json.dump(payload, stream, indent=2, ensure_ascii=False)
                stream.write("\n")
            Path(tmp_name).replace(self.path)
        finally:
            temp_path = Path(tmp_name)
            if temp_path.exists():
                temp_path.unlink()

    # -- secrets ---------------------------------------------------------
    @staticmethod
    def secret_name(provider: str) -> str:
        return f"api_key:{provider}"

    def get_api_key(self, provider: str) -> str | None:
        return self.secrets.get(self.secret_name(provider))

    def set_api_key(self, provider: str, key: str) -> None:
        if key.strip():
            self.secrets.set(self.secret_name(provider), key.strip())
        else:
            self.secrets.delete(self.secret_name(provider))

    def has_api_key(self, provider: str) -> bool:
        return bool(self.get_api_key(provider))


def _migrate(raw: dict[str, Any]) -> dict[str, Any]:
    """Bring a file written by an older release up to date, once."""
    version = raw.get("version", 1)
    if isinstance(version, int) and version >= CONFIG_VERSION:
        return raw
    updated = dict(raw)
    llm = updated.get("llm")
    if isinstance(llm, dict):
        # The old default asked before every request.
        updated["llm"] = {**llm, "always_preview": False}
    updated["version"] = CONFIG_VERSION
    return updated


def merge_with_defaults(raw: dict[str, Any]) -> AppConfig:
    """Validate a raw mapping, filling missing sections from defaults."""
    raw = _migrate(raw)
    base = default_config().model_dump(mode="python")
    for section, value in raw.items():
        if section in base and isinstance(base[section], dict) and isinstance(value, dict):
            base[section].update(value)
        elif section in base:
            base[section] = value
    return AppConfig.model_validate(base)
