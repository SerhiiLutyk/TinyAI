"""SafetyPolicy: path checks, tree checks, root governance and reparse points."""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from tidyai.safety import (
    Denylist,
    RejectReason,
    SafetyPolicy,
    SystemPaths,
    TreeVerdict,
)
from tidyai.safety import validator as validator_module

from .conftest import FakeSystem


def make_junction(link: Path, target: Path) -> bool:
    """Create a directory junction (works without administrator rights)."""
    result = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)],
        capture_output=True,
        text=True,
        check=False,
    )
    return result.returncode == 0 and link.exists()


windows_only = pytest.mark.skipif(os.name != "nt", reason="Windows junctions required")


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        ("", RejectReason.EMPTY_PATH),
        ("   ", RejectReason.EMPTY_PATH),
        ("\\\\server\\share\\cache", RejectReason.NETWORK_PATH),
        ("//server/share/cache", RejectReason.NETWORK_PATH),
        ("C:\\Users\\me\\..\\Windows", RejectReason.PATH_TRAVERSAL),
        ("relative\\cache", RejectReason.RELATIVE_PATH),
        ("C:\\", RejectReason.DRIVE_ROOT),
    ],
)
def test_check_path_rejects_structural_input(
    policy: SafetyPolicy, raw: str, reason: RejectReason
) -> None:
    verdict = policy.check_path(raw)
    assert verdict.allowed is False
    assert verdict.reason == str(reason)
    assert verdict.resolved is None


def test_check_path_requires_an_allowlist(fake_system: FakeSystem) -> None:
    policy = SafetyPolicy(system=fake_system.paths)
    verdict = policy.check_path(fake_system.temp / "a.tmp")
    assert verdict.reason == str(RejectReason.NO_ALLOWED_ROOTS)


def test_check_path_rejects_outside_allowlist(
    policy: SafetyPolicy, fake_system: FakeSystem
) -> None:
    verdict = policy.check_path(fake_system.root / "elsewhere" / "file.tmp")
    assert verdict.reason == str(RejectReason.OUTSIDE_ALLOWLIST)


def test_check_path_rejects_hard_denied_subtree(
    policy: SafetyPolicy, fake_system: FakeSystem
) -> None:
    git_dir = fake_system.temp / "repo" / ".git"
    git_dir.mkdir(parents=True)
    (git_dir / "config").write_text("x", encoding="utf-8")
    verdict = policy.check_path(git_dir / "config")
    assert verdict.reason == str(RejectReason.VCS_METADATA)


def test_check_path_accepts_a_regular_file(policy: SafetyPolicy, fake_system: FakeSystem) -> None:
    target = fake_system.temp / "cache" / "a.tmp"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"a")
    verdict = policy.check_path(target)
    assert verdict.allowed is True
    assert verdict.reason == "allowed"
    assert verdict.resolved == target


def test_check_delete_delegates_to_check_path(
    policy: SafetyPolicy, fake_system: FakeSystem
) -> None:
    target = fake_system.temp / "delete-me.tmp"
    target.write_bytes(b"x")
    assert policy.check_delete(target).allowed is True


def test_check_path_accepts_the_root_itself(policy: SafetyPolicy, fake_system: FakeSystem) -> None:
    assert policy.check_path(fake_system.temp).allowed is True


def test_check_path_require_exists(policy: SafetyPolicy, fake_system: FakeSystem) -> None:
    missing = fake_system.temp / "not-created.tmp"
    assert policy.check_path(missing, require_exists=True).reason == str(RejectReason.PATH_MISSING)
    assert policy.check_path(missing).allowed is True


def test_check_path_is_case_insensitive(policy: SafetyPolicy, fake_system: FakeSystem) -> None:
    target = fake_system.temp / "MixedCase.TMP"
    target.write_bytes(b"x")
    verdict = policy.check_path(str(target).upper())
    assert verdict.allowed is True


def test_check_path_accepts_trusted_windows_temp_root(fake_system: FakeSystem) -> None:
    windows_temp = fake_system.windows / "Temp"
    windows_temp.mkdir(parents=True, exist_ok=True)
    target = windows_temp / "cleanup.tmp"
    target.write_bytes(b"x")
    policy = SafetyPolicy(system=fake_system.paths)
    assert policy.add_root(windows_temp).accepted is True
    verdict = policy.check_path(target)
    assert verdict.allowed is True


def test_check_path_accepts_trusted_program_files_cache_root(fake_system: FakeSystem) -> None:
    cache_root = fake_system.program_files[0] / "Vendor" / "Cache"
    cache_root.mkdir(parents=True, exist_ok=True)
    target = cache_root / "blob.bin"
    target.write_bytes(b"x")
    policy = SafetyPolicy(system=fake_system.paths)
    assert policy.add_root(cache_root).accepted is True
    assert policy.check_path(target).allowed is True


@windows_only
def test_check_path_rejects_junction_escape(
    policy: SafetyPolicy, fake_system: FakeSystem, tmp_path: Path
) -> None:
    outside = tmp_path / "Outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("secret", encoding="utf-8")
    link = fake_system.temp / "innocent"
    assert make_junction(link, outside)
    verdict = policy.check_path(link / "secret.txt")
    assert verdict.reason == str(RejectReason.SYMLINK_ESCAPE)


@windows_only
def test_check_path_rejects_reparse_point_inside_root(
    policy: SafetyPolicy, fake_system: FakeSystem
) -> None:
    real = fake_system.temp / "real"
    real.mkdir()
    (real / "file.tmp").write_bytes(b"x")
    link = fake_system.temp / "alias"
    assert make_junction(link, real)
    verdict = policy.check_path(link / "file.tmp")
    assert verdict.reason == str(RejectReason.REPARSE_POINT)


def test_reparse_detection_handles_symlink_mode(
    policy: SafetyPolicy, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "plain.txt"
    target.write_text("x", encoding="utf-8")

    def fake_lstat(path: Path) -> object:
        if str(path) == str(target):
            raise OSError("ignore")
        return _original_lstat(path)

    _original_lstat = os.lstat
    monkeypatch.setattr(validator_module.os, "lstat", fake_lstat)
    # OSError means "could not inspect"; walking up eventually finds a real dir.
    assert policy._reparse_component(target) is False

    def symlink_lstat(path: Path) -> object:
        if str(path) == str(target):
            return SimpleNamespace(st_mode=stat.S_IFLNK, st_file_attributes=0)
        return _original_lstat(path)

    monkeypatch.setattr(validator_module.os, "lstat", symlink_lstat)
    assert policy._reparse_component(target) is True


@windows_only
def test_hard_deny_after_resolution(
    policy: SafetyPolicy, fake_system: FakeSystem, monkeypatch: pytest.MonkeyPatch
) -> None:
    system32 = fake_system.windows / "System32"
    system32.mkdir(parents=True, exist_ok=True)
    (system32 / "kernel32.dll").write_bytes(b"x")
    link = fake_system.temp / "redirect"
    assert make_junction(link, system32)
    root_policy = SafetyPolicy(system=fake_system.paths)
    assert root_policy.add_root(fake_system.root).accepted is True
    monkeypatch.setattr(root_policy, "_reparse_component", lambda _path: False)
    verdict = root_policy.check_path(link / "kernel32.dll")
    assert verdict.reason == str(RejectReason.SYSTEM_CRITICAL)


def test_soft_deny_from_denylist_still_blocks(
    policy: SafetyPolicy, fake_system: FakeSystem, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        policy.denylist,
        "check",
        lambda _path, **_: str(RejectReason.PROGRAM_DATA),
    )
    target = fake_system.temp / "a.tmp"
    target.write_bytes(b"x")
    assert policy.check_path(target).reason == str(RejectReason.PROGRAM_DATA)


# ---------------------------------------------------------------------------
# Root governance


def test_add_root_records_structural_and_hard_rejections(fake_system: FakeSystem) -> None:
    policy = SafetyPolicy(system=fake_system.paths)
    assert policy.add_root("").reason == str(RejectReason.EMPTY_PATH)
    assert policy.add_root("relative").reason == str(RejectReason.RELATIVE_PATH)
    assert policy.add_root(fake_system.windows / "System32").reason == str(
        RejectReason.SYSTEM_CRITICAL
    )
    assert policy.add_root(fake_system.profile / "Documents").reason == str(
        RejectReason.PROTECTED_USER_FOLDER
    )
    assert policy.roots == ()
    assert len(policy.rejected_roots) == 4
    assert policy.rejected_roots[0][1] == str(RejectReason.EMPTY_PATH)
    assert policy.rejected_roots[1][1] == str(RejectReason.RELATIVE_PATH)
    assert policy.rejected_roots[2][1] == str(RejectReason.SYSTEM_CRITICAL)
    assert policy.rejected_roots[3][1] == str(RejectReason.PROTECTED_USER_FOLDER)


def test_add_root_is_idempotent(fake_system: FakeSystem) -> None:
    policy = SafetyPolicy(system=fake_system.paths)
    assert policy.add_root(fake_system.temp).accepted is True
    assert policy.add_root(fake_system.temp).accepted is True
    assert policy.roots == (fake_system.temp,)


def test_constructor_registers_roots(fake_system: FakeSystem) -> None:
    policy = SafetyPolicy([fake_system.temp], system=fake_system.paths)
    assert policy.roots == (fake_system.temp,)


def test_remove_root(fake_system: FakeSystem) -> None:
    policy = SafetyPolicy(system=fake_system.paths)
    assert policy.add_root(fake_system.temp).accepted is True
    assert policy.remove_root(fake_system.temp) is True
    assert policy.roots == ()
    assert policy.remove_root(fake_system.temp) is False
    assert policy.remove_root("relative") is False


@pytest.mark.parametrize(
    ("relative", "reason"),
    [
        (Path("Temp"), RejectReason.WINDOWS_DIR),
        (Path("SoftwareDistribution") / "Download", RejectReason.WINDOWS_DIR),
    ],
)
def test_user_root_cannot_enter_windows(
    fake_system: FakeSystem, relative: Path, reason: RejectReason
) -> None:
    policy = SafetyPolicy(system=fake_system.paths)
    decision = policy.add_user_root(fake_system.windows / relative)
    assert decision.accepted is False
    assert decision.reason == str(reason)
    assert policy.roots == ()


def test_user_root_cannot_enter_program_files(fake_system: FakeSystem) -> None:
    policy = SafetyPolicy(system=fake_system.paths)
    assert policy.add_user_root(fake_system.program_files[1] / "App").reason == str(
        RejectReason.PROGRAM_FILES
    )


def test_user_root_cannot_enter_program_data(fake_system: FakeSystem) -> None:
    policy = SafetyPolicy(system=fake_system.paths)
    assert policy.add_user_root(fake_system.program_data / "Vendor").reason == str(
        RejectReason.PROGRAM_DATA
    )


@pytest.mark.parametrize(
    "relative",
    [
        Path(),
        Path("AppData"),
        Path("AppData") / "Local",
        Path("AppData") / "LocalLow",
        Path("AppData") / "Roaming",
    ],
)
def test_user_root_cannot_be_too_broad(fake_system: FakeSystem, relative: Path) -> None:
    policy = SafetyPolicy(system=fake_system.paths)
    root = (fake_system.profile / relative).resolve()
    expected = RejectReason.USER_PROFILE_ROOT if relative == Path() else RejectReason.ROOT_TOO_BROAD
    decision = policy.add_user_root(root)
    assert decision.accepted is False
    assert decision.reason == str(expected)


def test_user_root_cannot_be_an_ancestor_of_the_profile(fake_system: FakeSystem) -> None:
    policy = SafetyPolicy(system=fake_system.paths)
    decision = policy.add_user_root(fake_system.profile.parent)
    assert decision.accepted is False
    assert decision.reason == str(RejectReason.ROOT_TOO_BROAD)


def test_user_root_cannot_be_a_protected_user_folder(fake_system: FakeSystem) -> None:
    policy = SafetyPolicy(system=fake_system.paths)
    decision = policy.add_user_root(fake_system.profile / "Pictures")
    assert decision.accepted is False
    assert decision.reason == str(RejectReason.PROTECTED_USER_FOLDER)


def test_user_root_records_structural_rejections(fake_system: FakeSystem) -> None:
    policy = SafetyPolicy(system=fake_system.paths)
    assert policy.add_user_root("").reason == str(RejectReason.EMPTY_PATH)
    assert policy.add_user_root("C:\\").reason == str(RejectReason.DRIVE_ROOT)
    assert policy.add_user_root(fake_system.windows / "System32").reason == str(
        RejectReason.SYSTEM_CRITICAL
    )


def test_user_root_accepts_a_narrow_location(fake_system: FakeSystem, tmp_path: Path) -> None:
    policy = SafetyPolicy(system=fake_system.paths)
    custom = tmp_path / "CustomCache"
    assert policy.add_user_root(custom).accepted is True
    assert policy.add_user_root(custom).accepted is True
    assert policy.roots == (custom,)
    assert policy.add_user_root(fake_system.temp).accepted is True


# ---------------------------------------------------------------------------
# Tree checks


def test_check_tree_rejects_when_root_is_denied(
    policy: SafetyPolicy, fake_system: FakeSystem
) -> None:
    verdict = policy.check_tree(fake_system.windows / "Temp")
    assert verdict.allowed is False
    assert verdict.checked == 0
    assert verdict.rejected[0][1] == str(RejectReason.OUTSIDE_ALLOWLIST)


def test_check_tree_single_file(policy: SafetyPolicy, fake_system: FakeSystem) -> None:
    target = fake_system.temp / "single.tmp"
    target.write_bytes(b"x")
    verdict = policy.check_tree(target)
    assert verdict == TreeVerdict(allowed=True, checked=1)


def test_check_tree_walks_directories(policy: SafetyPolicy, fake_system: FakeSystem) -> None:
    tree = fake_system.temp / "tree"
    nested = tree / "nested"
    nested.mkdir(parents=True)
    (tree / "a.tmp").write_bytes(b"a")
    (nested / "b.tmp").write_bytes(b"b")
    verdict = policy.check_tree(tree)
    assert verdict.allowed is True
    assert verdict.checked == 3
    assert verdict.rejected == ()


def test_check_tree_rejects_protected_entry(policy: SafetyPolicy, fake_system: FakeSystem) -> None:
    tree = fake_system.temp / "repo"
    git_dir = tree / ".git"
    git_dir.mkdir(parents=True)
    (git_dir / "config").write_text("x", encoding="utf-8")
    (tree / "ok.tmp").write_bytes(b"x")
    verdict = policy.check_tree(tree)
    assert verdict.allowed is False
    assert len(verdict.rejected) == 1
    assert verdict.rejected[0][1] == str(RejectReason.VCS_METADATA)
    assert "rejected entries" in verdict.summary()


def test_check_tree_truncates(policy: SafetyPolicy, fake_system: FakeSystem) -> None:
    tree = fake_system.temp / "many"
    tree.mkdir()
    for index in range(3):
        (tree / f"f{index}.tmp").write_bytes(b"x")
    verdict = policy.check_tree(tree, max_entries=1)
    assert verdict.truncated is True
    assert verdict.allowed is False
    assert verdict.checked == 2
    assert verdict.summary() == "Tree could not be fully inspected"


def test_check_tree_warns_on_permission_errors(
    policy: SafetyPolicy, fake_system: FakeSystem, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = fake_system.temp / "guarded"
    locked = tree / "locked"
    locked.mkdir(parents=True)
    real_scandir = os.scandir

    def guarded_scandir(path: str | os.PathLike[str]) -> os.ScandirIterator[str]:
        if Path(path) == locked:
            raise PermissionError(str(path))
        return real_scandir(path)

    monkeypatch.setattr(validator_module.os, "scandir", guarded_scandir)
    verdict = policy.check_tree(tree)
    assert verdict.allowed is True
    assert verdict.warnings == (str(locked),)


class _FakeEntry:
    def __init__(self, path: Path) -> None:
        self.path = str(path)

    def stat(self, follow_symlinks: bool = True) -> os.stat_result:
        raise OSError("entry vanished")

    def is_dir(self, follow_symlinks: bool = True) -> bool:
        raise OSError("entry vanished")


class _FakeScan:
    def __init__(self, entries: list[_FakeEntry]) -> None:
        self._entries = entries

    def __enter__(self) -> list[_FakeEntry]:
        return self._entries

    def __exit__(self, *exc_info: object) -> bool:
        return False


def test_check_tree_treats_unreadable_entries_as_files(
    policy: SafetyPolicy, fake_system: FakeSystem, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = fake_system.temp / "racy"
    tree.mkdir()
    ghost = tree / "ghost.tmp"
    real_scandir = os.scandir

    def fake_scandir(path: str | os.PathLike[str]) -> object:
        if Path(path) == tree:
            return _FakeScan([_FakeEntry(ghost)])
        return real_scandir(path)

    monkeypatch.setattr(validator_module.os, "scandir", fake_scandir)
    verdict = policy.check_tree(tree)
    assert verdict.allowed is True
    assert verdict.checked == 1


def test_check_tree_survives_a_missing_root(policy: SafetyPolicy, fake_system: FakeSystem) -> None:
    verdict = policy.check_tree(fake_system.temp / "vanished")
    assert verdict.allowed is True
    assert verdict.warnings


def test_tree_verdict_summaries() -> None:
    assert TreeVerdict(allowed=True, checked=3).summary() == "3 entries within allowed roots"
    rejected = TreeVerdict(allowed=False, checked=1, rejected=(("C:\\x\\y", "vcs_metadata"),))
    assert rejected.summary() == "1 rejected entries; first: vcs_metadata (C:\\x\\y)"


def test_policy_uses_injected_denylist(fake_system: FakeSystem) -> None:
    denylist = Denylist(fake_system.paths)
    policy = SafetyPolicy(denylist=denylist)
    assert policy.denylist is denylist


def test_policy_exposes_extra_protected(fake_system: FakeSystem) -> None:
    vault = fake_system.profile / "Vault"
    policy = SafetyPolicy(system=fake_system.paths, extra_protected=[vault])
    assert policy.denylist.hard_reason(vault / "x") == str(RejectReason.PROTECTED_USER_FOLDER)


def test_check_tree_stops_when_asked(policy: SafetyPolicy, fake_system: FakeSystem) -> None:
    folder = fake_system.temp / "many"
    folder.mkdir()
    for index in range(3):
        (folder / f"{index}.tmp").write_bytes(b"x")
    verdict = policy.check_tree(folder, should_stop=lambda: True)
    assert verdict.truncated
    assert not verdict.allowed


def test_check_tree_denies_protected_children(
    policy: SafetyPolicy, fake_system: FakeSystem
) -> None:
    folder = fake_system.temp / "project"
    (folder / "nested" / ".git").mkdir(parents=True)
    (folder / "nested" / "wallet.dat").write_bytes(b"x")
    verdict = policy.check_tree(folder)
    assert not verdict.allowed
    reasons = {reason for _path, reason in verdict.rejected}
    assert {"vcs_metadata", "credentials"} <= reasons


def test_resolved_roots_follow_root_changes(policy: SafetyPolicy, fake_system: FakeSystem) -> None:
    extra = fake_system.windows / "Temp"
    extra.mkdir()
    target = extra / "a.tmp"
    assert not policy.check_delete(target).allowed
    policy.add_root(extra)
    assert policy.check_delete(target).allowed
    policy.remove_root(extra)
    assert not policy.check_delete(target).allowed


def test_single_items_inside_broad_locations(tmp_path: Path) -> None:
    profile = tmp_path / "Users" / "me"
    roaming = profile / "AppData" / "Roaming"
    (roaming / "some-launcher").mkdir(parents=True)
    system = SystemPaths(
        windows_dir=tmp_path / "Windows",
        program_files=(tmp_path / "Program Files",),
        program_data=tmp_path / "ProgramData",
        user_profile=profile,
    )
    policy = SafetyPolicy(denylist=Denylist(system))
    assert not policy.add_user_root(roaming).accepted
    assert policy.add_user_item(roaming / "some-launcher").accepted
    assert policy.check_delete(roaming / "some-launcher").allowed
    assert not policy.check_delete(roaming / "another").allowed
    assert policy.add_user_item(profile / "download.bin").accepted

    for refused in (
        roaming,
        profile / "AppData",
        profile / "Downloads",
        profile / ".config",
        profile,
        tmp_path / "Users",
        tmp_path / "Users" / "other",
        roaming / "Microsoft",
        profile / "AppData" / "Local" / "Packages",
        profile / "NTUSER.DAT",
        tmp_path / "$WinREAgent",
        profile / "Documents" / "essay",
        tmp_path / "Windows" / "Temp",
        tmp_path / "Program Files" / "App",
        Path("relative"),
    ):
        assert not policy.add_user_item(refused).accepted, refused


def test_system_attribute_probe(tmp_path: Path) -> None:
    assert not validator_module._has_system(tmp_path / "missing")
    assert not validator_module._has_system(tmp_path)
    marked = tmp_path / "marked"
    marked.write_text("x")
    subprocess.run(["attrib", "+S", str(marked)], check=True, capture_output=True)
    assert validator_module._has_system(marked)


def test_only_tolerable_findings_can_be_accepted(tmp_path: Path) -> None:
    folder = tmp_path / "work" / "project"
    (folder / ".git").mkdir(parents=True)
    (folder / ".git" / "HEAD").write_text("x")
    system = SystemPaths(
        windows_dir=tmp_path / "Windows",
        program_files=(tmp_path / "Program Files",),
        program_data=tmp_path / "ProgramData",
        user_profile=tmp_path / "Users" / "me",
    )
    policy = SafetyPolicy(denylist=Denylist(system))
    policy.add_user_root(tmp_path / "work")
    assert not policy.check_tree(folder).allowed
    accepted = policy.check_tree(folder, tolerate=validator_module.TOLERABLE)
    assert accepted.allowed and accepted.tolerated == ("vcs_metadata",)
    # Credentials cannot be tolerated, even when asked for and nested deeper.
    (folder / "x" / ".ssh").mkdir(parents=True)
    refused = policy.check_tree(folder, tolerate=frozenset({"vcs_metadata", "credentials"}))
    assert not refused.allowed and refused.rejected[0][1] == "credentials"
