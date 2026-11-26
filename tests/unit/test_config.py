from __future__ import annotations

import json
from pathlib import Path

import pytest

from tidyai.core import paths
from tidyai.core.config import (
    AppConfig,
    ConfigStore,
    InMemorySecretStore,
    default_config,
    merge_with_defaults,
)
from tidyai.core.logging import redact
from tidyai.core.utils import format_bytes, format_duration, human_datetime


def test_data_dir_follows_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TIDYAI_DATA_DIR", r"C:\temp\tidyai-test")
    assert str(paths.data_dir()).endswith("tidyai-test")
    assert paths.config_file().name == "config.json"
    assert paths.database_file().name == "tidyai.sqlite3"


def test_config_roundtrip(tmp_path: Path) -> None:
    secrets = InMemorySecretStore()
    store = ConfigStore(path=tmp_path / "config.json", secrets=secrets)
    config = store.load()
    config.ui.theme = "light"
    config.ui.accent_color = "#ff8800"
    config.llm.provider = "openai"
    config.llm.model = "gpt-4o-mini"
    store.save(config)

    reloaded = ConfigStore(path=tmp_path / "config.json", secrets=secrets).load()
    assert reloaded.ui.theme == "light"
    assert reloaded.ui.accent_color == "#FF8800"
    assert reloaded.llm.provider == "openai"

    payload = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    assert "api_key" not in json.dumps(payload).lower()


def test_invalid_config_falls_back_to_defaults(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text("{not valid json", encoding="utf-8")
    store = ConfigStore(path=path, secrets=InMemorySecretStore())
    assert store.load().llm.provider == "mock"


def test_merge_with_defaults_keeps_partial_sections() -> None:
    config = merge_with_defaults({"ui": {"theme": "light"}})
    assert config.ui.theme == "light"
    assert config.ui.language == "uk"
    assert config.safety.permanent_delete is False


def test_secrets_are_stored_outside_config(tmp_path: Path) -> None:
    secrets = InMemorySecretStore()
    store = ConfigStore(path=tmp_path / "config.json", secrets=secrets)
    store.load()
    store.set_api_key("gemini", "  secret-key  ")
    assert store.get_api_key("gemini") == "secret-key"
    assert store.has_api_key("gemini")
    store.set_api_key("gemini", "")
    assert store.get_api_key("gemini") is None
    text = ""
    if (tmp_path / "config.json").exists():
        text = (tmp_path / "config.json").read_text(encoding="utf-8")
    assert "secret-key" not in text


def test_accent_colour_validation() -> None:
    config = AppConfig.model_validate({"ui": {"accent_color": "not-a-color"}})
    assert config.ui.accent_color == "#0FA3A3"


def test_defaults_include_downloads() -> None:
    config = default_config()
    assert config.safety.large_file_roots
    assert config.llm.provider in {"mock", "gemini", "openai", "anthropic"}


def test_redact_hides_keys() -> None:
    assert "sk-secret" not in redact("api_key=sk-secret")
    assert "AIza1234567890abcdef" not in redact("token AIza1234567890abcdef")
    assert redact("nothing secret here") == "nothing secret here"


def test_formatters() -> None:
    assert format_bytes(0) == "0 B"
    assert format_bytes(1536) == "1.5 KB"
    assert format_bytes(5 * 1024**3) == "5.0 GB"
    assert format_duration(5) == "5 s"
    assert format_duration(65) == "1 min 5 s"
    assert format_duration(3660) == "1 h 1 min"
    assert human_datetime("not-a-date") == "not-a-date"


def test_old_settings_stop_asking_before_every_request(store: ConfigStore) -> None:
    store.path.write_text('{"version": 1, "llm": {"always_preview": true}}', encoding="utf-8")
    config = store.load()
    assert config.llm.always_preview is False
    assert config.version == 2
    # A choice made after the migration is respected.
    config.llm.always_preview = True
    store.save(config)
    assert store.load().llm.always_preview is True
