from __future__ import annotations

import json
from pathlib import Path

from tidyai.core.i18n import LOCALES_DIR, Translator


def _write_locales(directory: Path) -> None:
    (directory / "en.json").write_text(
        json.dumps({"hello": "Hello", "named": "Hi {name}", "only_en": "English only"}),
        encoding="utf-8",
    )
    (directory / "uk.json").write_text(
        json.dumps({"hello": "Привіт", "named": "Привіт, {name}"}),
        encoding="utf-8",
    )


def test_translator_switches_language(tmp_path: Path) -> None:
    _write_locales(tmp_path)
    translator = Translator("uk", locales_dir=tmp_path)
    assert translator.translate("hello") == "Привіт"
    translator.set_language("en")
    assert translator.translate("hello") == "Hello"


def test_translator_format_and_fallbacks(tmp_path: Path) -> None:
    _write_locales(tmp_path)
    translator = Translator("uk", locales_dir=tmp_path)
    assert translator.translate("named", name="Ada") == "Привіт, Ada"
    assert translator.translate("only_en") == "English only"
    assert translator.translate("missing.key") == "missing.key"
    assert translator.translate("named", unknown="x") == "Привіт, {name}"


def test_translator_notifies_listeners(tmp_path: Path) -> None:
    _write_locales(tmp_path)
    translator = Translator("uk", locales_dir=tmp_path)
    seen: list[str] = []
    unsubscribe = translator.on_change(seen.append)
    translator.set_language("en")
    translator.set_language("en")
    assert seen == ["en"]
    unsubscribe()
    translator.set_language("uk")
    assert seen == ["en"]


def test_bundled_locales_have_same_keys() -> None:
    en = json.loads((LOCALES_DIR / "en.json").read_text(encoding="utf-8"))
    uk = json.loads((LOCALES_DIR / "uk.json").read_text(encoding="utf-8"))
    missing_uk = set(en) - set(uk)
    missing_en = set(uk) - set(en)
    assert not missing_uk, f"Missing Ukrainian keys: {sorted(missing_uk)[:10]}"
    assert not missing_en, f"Missing English keys: {sorted(missing_en)[:10]}"
