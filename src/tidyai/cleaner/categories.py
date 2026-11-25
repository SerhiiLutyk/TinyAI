"""Shipped cleanup categories.

Every category is code-defined: the user can enable or disable it, but cannot
add arbitrary paths here.  User-supplied locations go through
``SafetyPolicy.add_user_root`` instead.  Roots are *containers whose children*
may be removed; deleting the root itself is never proposed.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from tidyai.core.config import SafetyConfig
from tidyai.safety import RiskLevel, SystemPaths


def safe_exists(path: Path) -> bool:
    """``Path.exists`` that treats "access denied" as present, never raising."""
    try:
        return path.exists()
    except PermissionError:
        return True
    except OSError:
        return False


@dataclass(frozen=True)
class CleanCategory:
    id: str
    title_key: str
    description_key: str
    glyph: str
    risk: RiskLevel
    roots: tuple[Path, ...] = ()
    files: tuple[Path, ...] = ()
    default_on: bool = False
    requires_admin: bool = False
    # Name of a finder ("large", "duplicates", "empty_dirs").  Finder roots are
    # user-selected folders and are held to the stricter user-root rules.
    finder: str = ""
    min_bytes: int = 0
    min_age_days: int = 0

    def has_targets(self) -> bool:
        return any(safe_exists(root) for root in self.roots) or any(
            expand_glob(pattern) for pattern in self.files
        )


@dataclass(frozen=True)
class CleanEnvironment:
    """Injectable OS layout so scans are deterministic in tests."""

    windows: Path
    user_profile: Path
    local_appdata: Path
    roaming_appdata: Path
    program_data: Path
    program_files: tuple[Path, ...] = ()

    @classmethod
    def defaults(cls) -> CleanEnvironment:
        profile = Path(os.environ.get("USERPROFILE") or Path.home())
        local = os.environ.get("LOCALAPPDATA")
        roaming = os.environ.get("APPDATA")
        program_data = os.environ.get("PROGRAMDATA") or r"C:\ProgramData"
        program_files = os.environ.get("PROGRAMFILES") or r"C:\Program Files"
        program_files_x86 = os.environ.get("PROGRAMFILES(X86)") or r"C:\Program Files (x86)"
        system_root = os.environ.get("SYSTEMROOT") or os.environ.get("WINDIR") or r"C:\Windows"
        return cls(
            windows=Path(system_root),
            user_profile=profile,
            local_appdata=Path(local) if local else profile / "AppData" / "Local",
            roaming_appdata=Path(roaming) if roaming else profile / "AppData" / "Roaming",
            program_data=Path(program_data),
            program_files=(Path(program_files), Path(program_files_x86)),
        )

    @property
    def system_paths(self) -> SystemPaths:
        return SystemPaths(
            windows_dir=self.windows,
            program_files=self.program_files,
            program_data=self.program_data,
            user_profile=self.user_profile,
        )


def expand_glob(pattern: Path) -> tuple[Path, ...]:
    """Expand a wildcard in the final component; never raises."""
    try:
        if not pattern.parent.is_dir():
            return ()
        matches = sorted(path for path in pattern.parent.glob(pattern.name) if path.is_file())
    except OSError:
        return ()
    return tuple(matches)


def _profile_caches(base: Path, subdirectories: Iterable[str]) -> list[Path]:
    """Find cache directories inside every browser/application profile."""
    if not base.is_dir():
        return []
    result: list[Path] = []
    try:
        profiles = sorted((entry for entry in base.iterdir() if entry.is_dir()), key=str)
    except OSError:
        return []
    for profile in profiles:
        for name in subdirectories:
            candidate = profile / name
            if candidate.is_dir():
                result.append(candidate)
    return result


def _existing(paths: Iterable[Path]) -> tuple[Path, ...]:
    seen: set[str] = set()
    result: list[Path] = []
    for path in paths:
        key = os.path.normcase(str(path))
        if key not in seen:
            seen.add(key)
            result.append(path)
    return tuple(result)


_CHROMIUM_CACHES = (
    "Cache",
    "Code Cache",
    "GPUCache",
    "ShaderCache",
    "GrShaderCache",
    "Service Worker/CacheStorage",
)


def browser_cache_roots(environment: CleanEnvironment) -> tuple[Path, ...]:
    local = environment.local_appdata
    roaming = environment.roaming_appdata
    roots: list[Path] = []
    for user_data in (
        local / "Google" / "Chrome" / "User Data",
        local / "Microsoft" / "Edge" / "User Data",
        local / "BraveSoftware" / "Brave-Browser" / "User Data",
        local / "Vivaldi" / "User Data",
        local / "Chromium" / "User Data",
    ):
        roots.extend(_profile_caches(user_data, _CHROMIUM_CACHES))
    opera = local / "Opera Software" / "Opera Stable"
    if opera.is_dir():
        roots.extend(
            opera / name for name in ("Cache", "Code Cache", "GPUCache") if (opera / name).is_dir()
        )
    for profiles in (
        local / "Mozilla" / "Firefox" / "Profiles",
        roaming / "Mozilla" / "Firefox" / "Profiles",
    ):
        roots.extend(_profile_caches(profiles, ("cache2",)))
    return _existing(roots)


def application_cache_roots(environment: CleanEnvironment) -> tuple[Path, ...]:
    local = environment.local_appdata
    roaming = environment.roaming_appdata
    candidates = (
        roaming / "discord" / "Cache",
        roaming / "discord" / "Code Cache",
        roaming / "discord" / "GPUCache",
        roaming / "Microsoft" / "Teams" / "Cache",
        roaming / "Microsoft" / "Teams" / "Code Cache",
        roaming / "Microsoft" / "Teams" / "GPUCache",
        roaming / "Code" / "Cache",
        roaming / "Code" / "CachedData",
        roaming / "Code" / "CachedExtensionVSIXs",
        local / "Steam" / "htmlcache",
        local / "Steam" / "appcache",
        local / "NVIDIA" / "DXCache",
        local / "NVIDIA" / "GLCache",
        local / "NVIDIA Corporation" / "NV_Cache",
        local / "AMD" / "DxCache",
        local / "AMD" / "GLCache",
        local / "Intel" / "ShaderCache",
        roaming / "npm-cache" / "_cacache",
        local / "pip" / "Cache",
        local / "NuGet" / "Cache",
    )
    return _existing(path for path in candidates if path.is_dir())


def build_categories(
    environment: CleanEnvironment | None = None,
    *,
    enabled: Mapping[str, bool] | None = None,
    safety: SafetyConfig | None = None,
) -> tuple[CleanCategory, ...]:
    """Return the shipped categories for this machine, in display order."""
    env = environment or CleanEnvironment.defaults()
    local = env.local_appdata
    windows = env.windows
    program_data = env.program_data

    categories: tuple[CleanCategory, ...] = (
        CleanCategory(
            id="temp",
            title_key="cleaner.category_temp",
            description_key="cleaner.category_temp_desc",
            glyph="⌛",
            risk=RiskLevel.SAFE,
            roots=_existing((env.user_profile / "AppData" / "Local" / "Temp", windows / "Temp")),
            default_on=True,
        ),
        CleanCategory(
            id="browser",
            title_key="cleaner.category_browser",
            description_key="cleaner.category_browser_desc",
            glyph="◎",
            risk=RiskLevel.SAFE,
            roots=browser_cache_roots(env),
            default_on=True,
        ),
        CleanCategory(
            id="app",
            title_key="cleaner.category_app",
            description_key="cleaner.category_app_desc",
            glyph="▤",
            risk=RiskLevel.SAFE,
            roots=application_cache_roots(env),
            default_on=True,
        ),
        CleanCategory(
            id="thumbnails",
            title_key="cleaner.category_thumbnails",
            description_key="cleaner.category_thumbnails_desc",
            glyph="▧",
            risk=RiskLevel.SAFE,
            files=(
                local / "Microsoft" / "Windows" / "Explorer" / "thumbcache_*.db",
                local / "Microsoft" / "Windows" / "Explorer" / "iconcache_*.db",
            ),
            default_on=True,
        ),
        CleanCategory(
            id="crash",
            title_key="cleaner.category_crash",
            description_key="cleaner.category_crash_desc",
            glyph="◍",
            risk=RiskLevel.SAFE,
            roots=_existing((local / "CrashDumps",)),
            default_on=True,
        ),
        CleanCategory(
            id="wer",
            title_key="cleaner.category_wer",
            description_key="cleaner.category_wer_desc",
            glyph="⚑",
            risk=RiskLevel.SAFE,
            roots=_existing(
                (
                    program_data / "Microsoft" / "Windows" / "WER" / "ReportQueue",
                    program_data / "Microsoft" / "Windows" / "WER" / "ReportArchive",
                    program_data / "Microsoft" / "Windows" / "WER" / "Temp",
                )
            ),
            default_on=True,
        ),
        CleanCategory(
            id="prefetch",
            title_key="cleaner.category_prefetch",
            description_key="cleaner.category_prefetch_desc",
            glyph="⚡",
            risk=RiskLevel.REVIEW,
            roots=_existing((windows / "Prefetch",)),
            requires_admin=True,
        ),
        CleanCategory(
            id="update",
            title_key="cleaner.category_update",
            description_key="cleaner.category_update_desc",
            glyph="↻",
            risk=RiskLevel.REVIEW,
            roots=_existing((windows / "SoftwareDistribution" / "Download",)),
            requires_admin=True,
        ),
        CleanCategory(
            id="delivery",
            title_key="cleaner.category_delivery",
            description_key="cleaner.category_delivery_desc",
            glyph="⇄",
            risk=RiskLevel.REVIEW,
            roots=_existing(
                (
                    windows
                    / "ServiceProfiles"
                    / "NetworkService"
                    / "AppData"
                    / "Local"
                    / "Microsoft"
                    / "Windows"
                    / "DeliveryOptimization"
                    / "Cache",
                    windows / "SoftwareDistribution" / "DeliveryOptimization",
                )
            ),
            requires_admin=True,
        ),
    )
    if safety is not None:
        categories += _finder_categories(safety)
    if enabled:
        return tuple(
            category for category in categories if enabled.get(category.id, True) is not False
        )
    return categories


def _finder_categories(safety: SafetyConfig) -> tuple[CleanCategory, ...]:
    large = _existing(Path(root) for root in safety.large_file_roots)
    duplicates = _existing(Path(root) for root in safety.duplicate_roots)
    return (
        CleanCategory(
            id="large",
            title_key="cleaner.category_large",
            description_key="cleaner.category_large_desc",
            glyph="◫",
            risk=RiskLevel.REVIEW,
            roots=large,
            finder="large",
            min_bytes=safety.large_file_min_mb * 1024 * 1024,
            min_age_days=safety.large_file_min_age_days,
        ),
        CleanCategory(
            id="duplicates",
            title_key="cleaner.category_duplicates",
            description_key="cleaner.category_duplicates_desc",
            glyph="⧉",
            risk=RiskLevel.REVIEW,
            roots=duplicates,
            finder="duplicates",
        ),
        CleanCategory(
            id="empty_dirs",
            title_key="cleaner.category_empty_dirs",
            description_key="cleaner.category_empty_dirs_desc",
            glyph="▢",
            risk=RiskLevel.REVIEW,
            roots=large,
            finder="empty_dirs",
        ),
    )
