"""Application data locations.

All mutable state lives under ``%APPDATA%/TidyAI`` on Windows.  The environment
variable ``TIDYAI_DATA_DIR`` overrides the location, which is what the test
suite and the screenshot generator use so that they never touch real user data.
"""

from __future__ import annotations

import os
from pathlib import Path

APP_NAME = "TidyAI"
APP_SLUG = "tidyai"


def data_dir() -> Path:
    """Return the per-user application data directory."""
    override = os.environ.get("TIDYAI_DATA_DIR")
    if override:
        return Path(override).expanduser().resolve()
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / APP_NAME
    return Path.home() / f".{APP_SLUG}"


def config_file() -> Path:
    return data_dir() / "config.json"


def database_file() -> Path:
    return data_dir() / "tidyai.sqlite3"


def log_dir() -> Path:
    return data_dir() / "logs"


def reports_dir() -> Path:
    return data_dir() / "reports"


def ensure_dirs() -> None:
    for path in (data_dir(), log_dir(), reports_dir()):
        path.mkdir(parents=True, exist_ok=True)


def default_downloads_dir() -> Path:
    """Best-effort location of the user's Downloads folder."""
    userprofile = os.environ.get("USERPROFILE")
    if userprofile:
        candidate = Path(userprofile) / "Downloads"
        if candidate.exists():
            return candidate
    return Path.home() / "Downloads"
