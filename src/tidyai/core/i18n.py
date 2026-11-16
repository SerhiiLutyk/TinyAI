"""Minimal JSON-based internationalisation layer.

Qt's ``.ts``/``.qm`` toolchain adds build friction without much benefit for a
project of this size, so translations live in versioned JSON dictionaries.  All
user-visible strings in the UI go through :func:`tr`; a missing key is logged
once and falls back to English, then to the key itself, so the UI never shows
blank labels.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from loguru import logger

from tidyai.core.config import LanguageCode

LOCALES_DIR = Path(__file__).parent / "locales"

SUPPORTED_LANGUAGES: dict[str, str] = {
    "uk": "Українська",
    "en": "English",
}


class Translator:
    def __init__(self, language: LanguageCode = "uk", locales_dir: Path | None = None) -> None:
        self._dir = locales_dir or LOCALES_DIR
        self._language: LanguageCode = language
        self._catalogs: dict[str, dict[str, str]] = {}
        self._listeners: list[Callable[[str], None]] = []
        self._missing: set[str] = set()
        self._load(language)
        self._load("en")

    def _load(self, language: str) -> dict[str, str]:
        if language in self._catalogs:
            return self._catalogs[language]
        path = self._dir / f"{language}.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            catalog = {str(k): str(v) for k, v in data.items()}
        except (OSError, ValueError) as exc:
            logger.warning("Cannot load locale {}: {}", language, exc)
            catalog = {}
        self._catalogs[language] = catalog
        return catalog

    @property
    def language(self) -> LanguageCode:
        return self._language

    def set_language(self, language: LanguageCode) -> None:
        if language == self._language:
            return
        self._load(language)
        self._language = language
        for listener in list(self._listeners):
            listener(language)

    def on_change(self, listener: Callable[[str], None]) -> Callable[[], None]:
        self._listeners.append(listener)

        def unsubscribe() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return unsubscribe

    def translate(self, key: str, **kwargs: Any) -> str:
        catalog = self._catalogs.get(self._language, {})
        text = catalog.get(key)
        if text is None:
            text = self._catalogs.get("en", {}).get(key)
        if text is None:
            if key not in self._missing:
                self._missing.add(key)
                logger.debug("Missing translation key: {}", key)
            return key
        if kwargs:
            try:
                return text.format(**kwargs)
            except (KeyError, IndexError):
                return text
        return text

    def available(self) -> dict[str, str]:
        return dict(SUPPORTED_LANGUAGES)


_translator = Translator()


def configure(language: LanguageCode) -> None:
    _translator.set_language(language)


def translator() -> Translator:
    return _translator


def tr(key: str, **kwargs: Any) -> str:
    return _translator.translate(key, **kwargs)
