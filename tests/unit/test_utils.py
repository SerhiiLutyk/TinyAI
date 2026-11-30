"""Tests for the small shared helpers in ``tidyai.core.utils``."""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from loguru import logger

from tidyai.core import utils
from tidyai.core.logging import reset_logging, setup_logging


def test_format_bytes_scales_units() -> None:
    assert utils.format_bytes(0) == "0 Б"
    assert utils.format_bytes(512) == "512 Б"
    assert utils.format_bytes(1536) == "1.5 КБ"
    assert utils.format_bytes(5 * 1024**3) == "5.0 ГБ"
    assert utils.format_bytes(1024**5) == "1.0 ПБ"
    assert utils.format_bytes(-10) == "0 Б"


def test_format_count_uses_spaces() -> None:
    assert utils.format_count(0) == "0"
    assert utils.format_count(1234567) == "1 234 567"


def test_format_duration_variants() -> None:
    assert utils.format_duration(0) == "0 s"
    assert utils.format_duration(59) == "59 s"
    assert utils.format_duration(125) == "2 min 5 s"
    assert utils.format_duration(3725) == "1 h 2 min"
    assert utils.format_duration(-5) == "0 s"


def test_format_days_thresholds() -> None:
    assert utils.format_days(0.5) == "< 1 day"
    assert utils.format_days(3) == "3 d"
    assert utils.format_days(59) == "59 d"
    assert utils.format_days(90) == "3.0 mo"
    assert utils.format_days(800) == "2.2 y"


def test_datetime_helpers_roundtrip() -> None:
    now = datetime.now(UTC).replace(microsecond=0)
    text = utils.utc_now_iso()
    assert utils.parse_iso(text) is not None
    assert utils.parse_iso("not-a-date") is None
    naive = utils.parse_iso("2024-01-02T03:04:05")
    assert naive is not None and naive.tzinfo is not None
    assert utils.human_datetime("bad") == "bad"
    human = utils.human_datetime(now.isoformat())
    assert len(human) == 16

    aware = now.astimezone(timezone(timedelta(hours=2)))
    assert utils.parse_iso(aware.isoformat()) == aware


def test_clamp() -> None:
    assert utils.clamp(5, 0, 10) == 5
    assert utils.clamp(-5, 0, 10) == 0
    assert utils.clamp(50, 0, 10) == 10


def test_sha_helpers(tmp_path: Path) -> None:
    assert utils.sha256_text("abc") == utils.sha256_text("abc")
    target = tmp_path / "file.bin"
    target.write_bytes(b"payload" * 1000)
    assert len(utils.sha256_file(target, chunk_size=16)) == 64


def test_shorten_path(monkeypatch: pytest.MonkeyPatch) -> None:
    long_path = Path(r"C:\Users\alex\AppData\Local\Temp\Chrome\Cache")
    assert utils.shorten_path(long_path) == r"…\Temp\Chrome\Cache"
    assert utils.shorten_path(long_path, parts=2) == r"…\Chrome\Cache"
    assert utils.shorten_path(r"C:\Temp\a") == r"C:\Temp\a"
    assert utils.shorten_path("plain-name") == "plain-name"

    monkeypatch.setattr(utils, "is_windows", lambda: True)
    monkeypatch.setattr(utils.subprocess, "Popen", lambda *_, **__: None)
    assert utils.open_in_explorer(r"C:\Temp")


def test_open_in_explorer_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    def explode(*_args: object, **_kwargs: object) -> None:
        raise OSError("no shell")

    monkeypatch.setattr(utils.subprocess, "Popen", explode)
    assert utils.open_in_explorer("missing") is False


def test_open_in_explorer_branches(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(utils.subprocess, "Popen", lambda args, **_: calls.append(list(args)))

    monkeypatch.setattr(utils, "is_windows", lambda: True)
    utils.open_in_explorer(tmp_path)
    assert calls[-1] == ["explorer", str(tmp_path)]

    monkeypatch.setattr(utils, "is_windows", lambda: False)
    monkeypatch.setattr(sys, "platform", "darwin")
    utils.open_in_explorer(tmp_path)
    assert calls[-1][0] == "open"

    monkeypatch.setattr(sys, "platform", "linux")
    utils.open_in_explorer(tmp_path)
    assert calls[-1][0] == "xdg-open"


def test_app_version_matches_package() -> None:
    assert utils.app_version() == utils.__version__


def test_logging_works_without_a_console(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The windowed executable starts with ``sys.stderr`` set to ``None``."""
    reset_logging()
    monkeypatch.setattr(sys, "stderr", None)
    try:
        assert setup_logging(log_directory=tmp_path).parent == tmp_path
    finally:
        logger.remove()
        reset_logging()


def test_wrappable_only_touches_long_words() -> None:
    assert utils.wrappable("Це звичайне речення, його не чіпаємо.") == (
        "Це звичайне речення, його не чіпаємо."
    )
    long = "C:\\Windows\\System32\\DriverStore\\" + "a" * 45
    broken = utils.wrappable(long)
    assert broken.replace("\u200b", "") == long
    assert max(len(part) for part in broken.split("\u200b")) <= 20
