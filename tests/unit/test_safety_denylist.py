"""Denylist tiers: hard protection, soft protection and cache exceptions."""

from __future__ import annotations

from pathlib import Path

import pytest

from tidyai.safety import RejectReason
from tidyai.safety.denylist import Denylist, SystemPaths
from tidyai.safety.denylist import is_within as denylist_is_within

from .conftest import FakeSystem


def test_system_paths_defaults_follow_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SYSTEMROOT", r"D:\Win")
    monkeypatch.setenv("PROGRAMFILES", r"D:\Apps")
    monkeypatch.setenv("PROGRAMFILES(X86)", r"D:\Apps32")
    monkeypatch.setenv("PROGRAMDATA", r"D:\Data")
    monkeypatch.setenv("USERPROFILE", r"D:\Users\me")
    paths = SystemPaths.defaults()
    assert paths.windows_dir == Path(r"D:\Win")
    assert paths.program_files == (Path(r"D:\Apps"), Path(r"D:\Apps32"))
    assert paths.program_data == Path(r"D:\Data")
    assert paths.user_profile == Path(r"D:\Users\me")


def test_system_paths_defaults_have_windows_fallbacks(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("SYSTEMROOT", "WINDIR", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMDATA"):
        monkeypatch.delenv(name, raising=False)
    paths = SystemPaths.defaults()
    assert paths.windows_dir.is_absolute()
    assert paths.program_data.is_absolute()
    assert all(path.is_absolute() for path in paths.program_files)


@pytest.mark.parametrize(
    ("relative", "reason"),
    [
        (Path("Windows") / "System32" / "drivers" / "etc" / "hosts", RejectReason.SYSTEM_CRITICAL),
        (Path("Windows") / "SysWOW64" / "kernel32.dll", RejectReason.SYSTEM_CRITICAL),
        (Path("Windows") / "WinSxS" / "component", RejectReason.SYSTEM_CRITICAL),
        (Path("Windows") / "Boot" / "BCD", RejectReason.SYSTEM_CRITICAL),
        (Path("Windows") / "Recovery" / "WinRE.wim", RejectReason.SYSTEM_CRITICAL),
        (Path("Windows.old") / "Users", RejectReason.SYSTEM_CRITICAL),
        (Path("$Recycle.Bin") / "S-1-5-21", RejectReason.RECYCLE_BIN),
        (Path("System Volume Information") / "restore", RejectReason.SYSTEM_VOLUME),
        (Path("project") / ".git" / "config", RejectReason.VCS_METADATA),
        (Path("project") / ".svn" / "entries", RejectReason.VCS_METADATA),
        (Path("project") / ".hg" / "store", RejectReason.VCS_METADATA),
        (Path("profile") / ".ssh" / "id_rsa", RejectReason.CREDENTIALS),
        (Path("profile") / ".aws" / "credentials", RejectReason.CREDENTIALS),
        (Path("profile") / ".azure" / "token", RejectReason.CREDENTIALS),
        (Path("profile") / ".gnupg" / "secring", RejectReason.CREDENTIALS),
        (Path("profile") / ".kube" / "config", RejectReason.CREDENTIALS),
        (Path("wallet") / "data", RejectReason.CREDENTIALS),
        (Path("Wallets") / "data", RejectReason.CREDENTIALS),
        (Path("keystore") / "data", RejectReason.CREDENTIALS),
        (Path("OneDrive") / "notes.txt", RejectReason.CLOUD_SYNC),
        (Path("Dropbox") / "notes.txt", RejectReason.CLOUD_SYNC),
        (Path("Google Drive") / "notes.txt", RejectReason.CLOUD_SYNC),
        (Path("GoogleDrive") / "notes.txt", RejectReason.CLOUD_SYNC),
        (Path("iCloud Drive") / "notes.txt", RejectReason.CLOUD_SYNC),
        (Path("SharePoint") / "notes.txt", RejectReason.CLOUD_SYNC),
    ],
)
def test_hard_protected_components(
    fake_system: FakeSystem, relative: Path, reason: RejectReason
) -> None:
    denylist = Denylist(fake_system.paths)
    assert denylist.hard_reason(fake_system.root / "probe" / relative) == str(reason)


def test_drive_root_is_hard_protected() -> None:
    denylist = Denylist(
        SystemPaths(
            windows_dir=Path(r"C:\Windows"),
            program_files=(Path(r"C:\Program Files"),),
            program_data=Path(r"C:\ProgramData"),
            user_profile=Path(r"C:\Users\me"),
        )
    )
    assert denylist.hard_reason(Path("C:\\")) == str(RejectReason.DRIVE_ROOT)


@pytest.mark.parametrize(
    ("name", "reason"),
    [
        ("wallet.dat", RejectReason.CREDENTIALS),
        ("id_rsa", RejectReason.CREDENTIALS),
        ("id_dsa", RejectReason.CREDENTIALS),
        ("id_ecdsa", RejectReason.CREDENTIALS),
        ("id_ed25519", RejectReason.CREDENTIALS),
        ("credentials.json", RejectReason.CREDENTIALS),
        (".env", RejectReason.CREDENTIALS),
        ("key4.db", RejectReason.CREDENTIALS),
        ("logins.json", RejectReason.CREDENTIALS),
        ("cookies", RejectReason.BROWSER_PROFILE),
        ("cookies-journal", RejectReason.BROWSER_PROFILE),
        ("cookies.sqlite", RejectReason.CREDENTIALS),
        ("login data", RejectReason.BROWSER_PROFILE),
        ("web data", RejectReason.BROWSER_PROFILE),
        ("History", RejectReason.CREDENTIALS),
        ("Bookmarks", RejectReason.CREDENTIALS),
        ("Local State", RejectReason.CREDENTIALS),
    ],
)
def test_sensitive_file_names(fake_system: FakeSystem, name: str, reason: RejectReason) -> None:
    denylist = Denylist(fake_system.paths)
    assert denylist.hard_reason(fake_system.root / "probe" / name) == str(reason)


@pytest.mark.parametrize(
    "relative",
    [
        Path("Chrome") / "User Data" / "Default" / "Preferences",
        Path("Chrome") / "User Data" / "Default" / "Extensions" / "abc",
        Path("Firefox") / "Profiles" / "abc.default" / "prefs.js",
        Path("Edge") / "User Data" / "Default" / "Extension State",
    ],
)
def test_browser_profiles_are_protected(fake_system: FakeSystem, relative: Path) -> None:
    denylist = Denylist(fake_system.paths)
    path = fake_system.root / "probe" / relative
    assert denylist.hard_reason(path) == str(RejectReason.BROWSER_PROFILE)


@pytest.mark.parametrize(
    "relative",
    [
        Path("Chrome") / "User Data" / "Default" / "Cache" / "f_000001",
        Path("Chrome") / "User Data" / "Default" / "Code Cache" / "js" / "index",
        Path("Chrome") / "User Data" / "Default" / "GPUCache" / "data_0",
        Path("Firefox") / "Profiles" / "abc.default" / "cache2" / "entries" / "X",
        Path("Edge") / "User Data" / "Default" / "Service Worker" / "CacheStorage" / "x",
    ],
)
def test_browser_cache_subtrees_are_not_hard_denied(
    fake_system: FakeSystem, relative: Path
) -> None:
    denylist = Denylist(fake_system.paths)
    assert denylist.hard_reason(fake_system.root / "probe" / relative) is None


def test_user_profile_root_is_protected(fake_system: FakeSystem) -> None:
    denylist = Denylist(fake_system.paths)
    assert denylist.hard_reason(fake_system.profile) == str(RejectReason.USER_PROFILE_ROOT)


@pytest.mark.parametrize(
    "relative",
    [
        Path("Documents"),
        Path("Desktop"),
        Path("Pictures"),
        Path("Videos"),
        Path("Music"),
        Path("Saved Games"),
        Path("Contacts"),
        Path("Favorites"),
        Path("Links"),
        Path("Searches"),
        Path("Documents") / "taxes" / "2025.pdf",
    ],
)
def test_protected_user_folders(fake_system: FakeSystem, relative: Path) -> None:
    denylist = Denylist(fake_system.paths)
    assert denylist.hard_reason(fake_system.profile / relative) == str(
        RejectReason.PROTECTED_USER_FOLDER
    )


def test_extra_protected_folders(fake_system: FakeSystem) -> None:
    vault = fake_system.profile / "Vault"
    denylist = Denylist(fake_system.paths, extra_protected=[vault])
    assert denylist.hard_reason(vault / "secret.bin") == str(RejectReason.PROTECTED_USER_FOLDER)


def test_exact_system_directories_are_protected(fake_system: FakeSystem) -> None:
    denylist = Denylist(fake_system.paths)
    assert denylist.hard_reason(fake_system.windows) == str(RejectReason.WINDOWS_DIR)
    assert denylist.hard_reason(fake_system.program_data) == str(RejectReason.PROGRAM_DATA)
    for program_files in fake_system.program_files:
        assert denylist.hard_reason(program_files) == str(RejectReason.PROGRAM_FILES)


def test_ordinary_file_is_not_protected(fake_system: FakeSystem) -> None:
    denylist = Denylist(fake_system.paths)
    assert denylist.hard_reason(fake_system.temp / "a.tmp") is None


@pytest.mark.parametrize(
    ("relative", "reason"),
    [
        (Path("Temp"), RejectReason.WINDOWS_DIR),
        (Path("SoftwareDistribution") / "Download", RejectReason.WINDOWS_DIR),
    ],
)
def test_soft_reason_for_windows(
    fake_system: FakeSystem, relative: Path, reason: RejectReason
) -> None:
    denylist = Denylist(fake_system.paths)
    assert denylist.soft_reason(fake_system.windows / relative) == str(reason)


def test_soft_reason_for_program_files_and_data(fake_system: FakeSystem) -> None:
    denylist = Denylist(fake_system.paths)
    assert denylist.soft_reason(fake_system.program_files[0] / "App") == str(
        RejectReason.PROGRAM_FILES
    )
    assert denylist.soft_reason(fake_system.program_data / "Vendor") == str(
        RejectReason.PROGRAM_DATA
    )
    assert denylist.soft_reason(fake_system.temp / "file.tmp") is None


def test_check_soft_denies_without_exception(fake_system: FakeSystem) -> None:
    denylist = Denylist(fake_system.paths)
    assert denylist.check(fake_system.windows / "Temp" / "x.tmp") == str(RejectReason.WINDOWS_DIR)


def test_check_allows_registered_cache_exception(fake_system: FakeSystem) -> None:
    denylist = Denylist(fake_system.paths)
    exception = fake_system.windows / "Temp"
    assert denylist.check(exception / "x.tmp", exceptions=[exception]) is None


def test_check_ignores_unrelated_exceptions(fake_system: FakeSystem) -> None:
    denylist = Denylist(fake_system.paths)
    verdict = denylist.check(fake_system.windows / "Temp" / "x.tmp", exceptions=[fake_system.temp])
    assert verdict == str(RejectReason.WINDOWS_DIR)


def test_is_within_handles_drive_roots() -> None:
    assert denylist_is_within(Path("C:\\Users"), Path("C:\\")) is True
    assert denylist_is_within(Path("D:\\Users"), Path("C:\\")) is False


def test_hard_rules_ignore_exceptions(fake_system: FakeSystem) -> None:
    denylist = Denylist(fake_system.paths)
    exception = fake_system.windows / "System32"
    assert denylist.check(exception / "kernel32.dll", exceptions=[exception]) == str(
        RejectReason.SYSTEM_CRITICAL
    )


def test_check_is_case_insensitive(fake_system: FakeSystem) -> None:
    denylist = Denylist(fake_system.paths)
    upper = Path(str(fake_system.windows / "Temp" / "X.TMP").upper())
    assert denylist.check(upper) == str(RejectReason.WINDOWS_DIR)
    escaped = Path(str(fake_system.temp / ".GIT" / "config").upper())
    assert denylist.hard_reason(escaped) == str(RejectReason.VCS_METADATA)
