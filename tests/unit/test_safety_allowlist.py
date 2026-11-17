"""Allowlist, normalisation and root-validation tests (adversarial paths)."""

from __future__ import annotations

from pathlib import Path

import pytest

from tidyai.safety import RejectReason
from tidyai.safety.allowlist import (
    Allowlist,
    has_traversal,
    is_drive_root,
    is_unc,
    normalize,
    validate_root,
)
from tidyai.safety.allowlist import is_within as allowlist_is_within


def test_normalize_makes_paths_absolute_and_collapses_dots(tmp_path: Path) -> None:
    assert normalize(str(tmp_path / "a" / ".." / "b")) == tmp_path / "b"


def test_normalize_expands_environment_variables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TIDYAI_TEST_ROOT", str(tmp_path))
    assert normalize("%TIDYAI_TEST_ROOT%\\cache") == tmp_path / "cache"


def test_normalize_accepts_path_objects(tmp_path: Path) -> None:
    assert normalize(tmp_path / "x") == tmp_path / "x"


def test_is_drive_root(tmp_path: Path) -> None:
    assert is_drive_root(Path("C:/")) is True
    assert is_drive_root(tmp_path) is False


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("C:\\Users\\me\\..\\Windows", True),
        ("C:/Users/me/../Windows", True),
        ("..", True),
        ("C:\\Users\\me\\Documents", False),
        ("C:\\Users\\me..\\Documents", False),
    ],
)
def test_has_traversal(raw: str, expected: bool) -> None:
    assert has_traversal(raw) is expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("\\\\server\\share", True),
        ("//server/share", True),
        ("C:\\local", False),
        ("relative", False),
    ],
)
def test_is_unc(raw: str, expected: bool) -> None:
    assert is_unc(raw) is expected


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        ("", RejectReason.EMPTY_PATH),
        ("   ", RejectReason.EMPTY_PATH),
        ("\\\\server\\share\\temp", RejectReason.NETWORK_PATH),
        ("//server/share/temp", RejectReason.NETWORK_PATH),
        ("C:\\Users\\me\\..\\Windows", RejectReason.PATH_TRAVERSAL),
        ("relative\\folder", RejectReason.RELATIVE_PATH),
        ("C:\\", RejectReason.DRIVE_ROOT),
    ],
)
def test_validate_root_rejects_dangerous_input(raw: str, reason: RejectReason) -> None:
    decision = validate_root(raw)
    assert not decision.accepted
    assert decision.reason == str(reason)
    assert decision.path is None


def test_validate_root_accepts_normal_location(tmp_path: Path) -> None:
    decision = validate_root(tmp_path / "Downloads")
    assert decision.accepted is True
    assert decision.reason == "accepted"
    assert decision.path == tmp_path / "Downloads"


def test_validate_root_normalises_the_extension(tmp_path: Path) -> None:
    decision = validate_root(str(tmp_path) + "\\a\\..\\b")
    assert decision.accepted is False  # traversal is rejected before normalisation
    decision = validate_root(str(tmp_path / "a") + "\\b")
    assert decision.path == tmp_path / "a" / "b"


def test_allowlist_add_and_properties(tmp_path: Path) -> None:
    allowlist = Allowlist([tmp_path / "one", tmp_path / "two"])
    assert allowlist.roots == (tmp_path / "one", tmp_path / "two")
    assert allowlist.rejected == ()


def test_allowlist_rejects_dangerous_roots(tmp_path: Path) -> None:
    allowlist = Allowlist(["", "relative", "C:\\", "\\\\server\\share"])
    assert allowlist.roots == ()
    assert [reason for _, reason in allowlist.rejected] == [
        str(RejectReason.EMPTY_PATH),
        str(RejectReason.RELATIVE_PATH),
        str(RejectReason.DRIVE_ROOT),
        str(RejectReason.NETWORK_PATH),
    ]


def test_allowlist_ignores_duplicate_roots(tmp_path: Path) -> None:
    allowlist = Allowlist()
    allowlist.add(tmp_path / "cache")
    allowlist.add(str(tmp_path / "CACHE").upper())
    assert len(allowlist.roots) == 1


def test_allowlist_contains_is_case_insensitive(tmp_path: Path) -> None:
    allowlist = Allowlist([tmp_path / "Cache"])
    assert allowlist.contains(tmp_path / "cache" / "deep" / "file.tmp")
    assert allowlist.contains(str(tmp_path / "CACHE").upper())
    assert not allowlist.contains(tmp_path / "other")


def test_allowlist_contains_resolved(tmp_path: Path) -> None:
    allowlist = Allowlist([tmp_path])
    assert allowlist.contains_resolved(tmp_path / "nested")
    assert not allowlist.contains_resolved(tmp_path.parent)


def test_allowlist_contains_does_not_accept_sibling_prefix(tmp_path: Path) -> None:
    allowlist = Allowlist([tmp_path / "Cache"])
    assert not allowlist.contains(tmp_path / "CacheOther" / "file.tmp")


def test_allowlist_matching_root_prefers_most_specific(tmp_path: Path) -> None:
    allowlist = Allowlist([tmp_path, tmp_path / "Cache" / "Chrome"])
    match = allowlist.matching_root(tmp_path / "Cache" / "Chrome" / "f_0001")
    assert match == tmp_path / "Cache" / "Chrome"
    assert allowlist.matching_root(tmp_path.parent) is None


def test_allowlist_remove(tmp_path: Path) -> None:
    allowlist = Allowlist([tmp_path / "a"])
    assert allowlist.remove(str(tmp_path / "A").upper()) is True
    assert allowlist.roots == ()
    assert allowlist.remove(tmp_path / "a") is False
    assert allowlist.remove("C:\\") is False
    assert allowlist.remove("relative") is False


def test_allowlist_remove_finds_a_later_root(tmp_path: Path) -> None:
    allowlist = Allowlist([tmp_path / "a", tmp_path / "b"])
    assert allowlist.remove(tmp_path / "b") is True
    assert allowlist.roots == (tmp_path / "a",)


def test_is_within_handles_drive_roots() -> None:
    assert allowlist_is_within(Path("C:\\Users"), Path("C:\\")) is True
    assert allowlist_is_within(Path("D:\\Users"), Path("C:\\")) is False
