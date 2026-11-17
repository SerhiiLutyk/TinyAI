"""The deny side of the safety policy: what TidyAI must never touch.

The denylist has two tiers:

* **hard** rules cannot be overridden by configuration or by an allowlist
  exception (System32, WinSxS, Recycle Bin internals, .git, SSH keys, cloud
  sync roots, protected user folders, credential stores...);
* **soft** rules protect broad OS areas (Windows, Program Files, ProgramData)
  but allow explicit cache exceptions that categories register (Windows\\Temp,
  SoftwareDistribution\\Download, ProgramData\\...\\WER...).

Paths are compared case-insensitively, which matches NTFS semantics.
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from tidyai.safety.models import RejectReason

HARD_COMPONENTS: dict[str, RejectReason] = {
    "system32": RejectReason.SYSTEM_CRITICAL,
    "syswow64": RejectReason.SYSTEM_CRITICAL,
    "winsxs": RejectReason.SYSTEM_CRITICAL,
    "boot": RejectReason.SYSTEM_CRITICAL,
    "recovery": RejectReason.SYSTEM_CRITICAL,
    "windows.old": RejectReason.SYSTEM_CRITICAL,
    "$recycle.bin": RejectReason.RECYCLE_BIN,
    "system volume information": RejectReason.SYSTEM_VOLUME,
    ".git": RejectReason.VCS_METADATA,
    ".svn": RejectReason.VCS_METADATA,
    ".hg": RejectReason.VCS_METADATA,
    ".ssh": RejectReason.CREDENTIALS,
    ".aws": RejectReason.CREDENTIALS,
    ".azure": RejectReason.CREDENTIALS,
    ".gnupg": RejectReason.CREDENTIALS,
    ".kube": RejectReason.CREDENTIALS,
    "keystore": RejectReason.CREDENTIALS,
    "wallet": RejectReason.CREDENTIALS,
    "wallets": RejectReason.CREDENTIALS,
}

CLOUD_COMPONENTS = (
    "onedrive",
    "dropbox",
    "google drive",
    "googledrive",
    "icloud drive",
    "sharepoint",
)

PROTECTED_USER_FOLDERS = (
    "Documents",
    "Desktop",
    "Pictures",
    "Videos",
    "Music",
    "Saved Games",
    "Contacts",
    "Favorites",
    "Links",
    "Searches",
)

SENSITIVE_FILE_NAMES = frozenset(
    {
        "wallet.dat",
        "id_rsa",
        "id_dsa",
        "id_ecdsa",
        "id_ed25519",
        "credentials",
        "credentials.json",
        ".env",
        "key4.db",
        "key3.db",
        "logins.json",
        "login data",
        "login data-journal",
        "cookies",
        "cookies-journal",
        "cookies.sqlite",
        "web data",
        "places.sqlite",
        "history",
        "bookmarks",
        "local state",
    }
)

BROWSER_PROFILE_MARKERS = ("user data", "profiles")
BROWSER_CACHE_MARKERS = ("cache", "code cache", "gpucache", "cache2", "cachestorage")


def _components(path: Path) -> tuple[str, ...]:
    return tuple(part.lower() for part in path.parts)


def _normcase_text(path: Path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))  # noqa: PTH100


def is_within(child: Path, root: Path) -> bool:
    """Case-insensitive containment check that also works for drive roots."""
    child_text = _normcase_text(child)
    root_text = _normcase_text(root)
    if child_text == root_text:
        return True
    if not root_text.endswith(os.sep):
        root_text += os.sep
    return child_text.startswith(root_text)


@dataclass(frozen=True)
class SystemPaths:
    """Injected OS locations so the denylist is testable with fake trees."""

    windows_dir: Path
    program_files: tuple[Path, ...]
    program_data: Path
    user_profile: Path

    @classmethod
    def defaults(cls) -> SystemPaths:
        system_root = os.environ.get("SYSTEMROOT") or os.environ.get("WINDIR") or r"C:\Windows"
        program_files = os.environ.get("PROGRAMFILES") or r"C:\Program Files"
        program_files_x86 = os.environ.get("PROGRAMFILES(X86)") or r"C:\Program Files (x86)"
        program_data = os.environ.get("PROGRAMDATA") or r"C:\ProgramData"
        profile = os.environ.get("USERPROFILE") or str(Path.home())
        return cls(
            windows_dir=Path(system_root),
            program_files=tuple(
                path for path in (Path(program_files), Path(program_files_x86)) if str(path)
            ),
            program_data=Path(program_data),
            user_profile=Path(profile),
        )


class Denylist:
    def __init__(
        self,
        system: SystemPaths | None = None,
        *,
        extra_protected: Iterable[Path] = (),
    ) -> None:
        self.system = system or SystemPaths.defaults()
        self._protected_folders: tuple[Path, ...] = tuple(
            self.system.user_profile / name for name in PROTECTED_USER_FOLDERS
        ) + tuple(extra_protected)

    # ------------------------------------------------------------------
    def hard_reason(self, path: Path) -> str | None:
        if path.parent == path:
            return str(RejectReason.DRIVE_ROOT)
        components = _components(path)
        name = path.name.lower()

        for component in components:
            reason = HARD_COMPONENTS.get(component)
            if reason is not None:
                return str(reason)

        if name in SENSITIVE_FILE_NAMES:
            if name in {"cookies", "cookies-journal", "login data", "web data"}:
                return str(RejectReason.BROWSER_PROFILE)
            return str(RejectReason.CREDENTIALS)

        if any(cloud in component for component in components for cloud in CLOUD_COMPONENTS):
            return str(RejectReason.CLOUD_SYNC)

        if "user data" in components and not any(
            marker in component for component in components for marker in BROWSER_CACHE_MARKERS
        ):
            return str(RejectReason.BROWSER_PROFILE)
        if "profiles" in components and not any(
            marker in component for component in components for marker in BROWSER_CACHE_MARKERS
        ):
            return str(RejectReason.BROWSER_PROFILE)

        if _normcase_text(path) == _normcase_text(self.system.user_profile):
            return str(RejectReason.USER_PROFILE_ROOT)
        for folder in self._protected_folders:
            if is_within(path, folder):
                return str(RejectReason.PROTECTED_USER_FOLDER)

        if _normcase_text(path) == _normcase_text(self.system.windows_dir):
            return str(RejectReason.WINDOWS_DIR)
        if _normcase_text(path) == _normcase_text(self.system.program_data):
            return str(RejectReason.PROGRAM_DATA)
        for program_files in self.system.program_files:
            if _normcase_text(path) == _normcase_text(program_files):
                return str(RejectReason.PROGRAM_FILES)
        return None

    def soft_reason(self, path: Path) -> str | None:
        if is_within(path, self.system.windows_dir):
            return str(RejectReason.WINDOWS_DIR)
        for program_files in self.system.program_files:
            if is_within(path, program_files):
                return str(RejectReason.PROGRAM_FILES)
        if is_within(path, self.system.program_data):
            return str(RejectReason.PROGRAM_DATA)
        return None

    def check(self, path: Path, *, exceptions: Iterable[Path] = ()) -> str | None:
        """Return a rejection reason, or ``None`` when the path may be eligible."""
        hard = self.hard_reason(path)
        if hard is not None:
            return hard
        for exception in exceptions:
            if is_within(path, exception):
                return None
        return self.soft_reason(path)
