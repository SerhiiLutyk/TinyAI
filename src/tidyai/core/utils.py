"""Small, dependency-free helpers shared across layers."""

from __future__ import annotations

import hashlib
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from tidyai import __version__

_UNITS = ("B", "KB", "MB", "GB", "TB", "PB")


def format_bytes(size: int | float, *, decimals: int = 1) -> str:
    """Format a byte count as a compact human readable string."""
    value = float(max(0.0, size))
    for unit in _UNITS:
        if value < 1024.0 or unit == _UNITS[-1]:
            if unit == "B":
                return f"{int(value)} {unit}"
            return f"{value:.{decimals}f} {unit}"
        value /= 1024.0
    return f"{value:.{decimals}f} PB"  # pragma: no cover - unreachable


def format_count(value: int) -> str:
    return f"{value:,}".replace(",", " ")


def format_duration(seconds: float) -> str:
    total = int(max(0, seconds))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours} h {minutes} min"
    if minutes:
        return f"{minutes} min {secs} s"
    return f"{secs} s"


def format_days(days: float) -> str:
    if days < 1:
        return "< 1 day"
    if days < 60:
        return f"{int(days)} d"
    if days < 365:
        return f"{days / 30:.1f} mo"
    return f"{days / 365:.1f} y"


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def parse_iso(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def human_datetime(value: str) -> str:
    """Format an ISO timestamp in the local timezone."""
    parsed = parse_iso(value)
    if parsed is None:
        return value
    local = parsed.astimezone()
    return local.strftime("%Y-%m-%d %H:%M")


def clamp(value: float, minimum: float, maximum: float) -> float:
    return max(minimum, min(maximum, value))


def is_windows() -> bool:
    return sys.platform == "win32"


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while True:
            chunk = stream.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def open_in_explorer(path: Path | str) -> bool:
    """Open Explorer at the given path; never raises."""
    target = str(path)
    try:
        if is_windows():
            if Path(target).is_dir():
                subprocess.Popen(["explorer", target])
            else:
                subprocess.Popen(["explorer", "/select,", target])
            return True
        if sys.platform == "darwin":  # pragma: no cover - macOS
            flag = "-R" if Path(target).is_file() else target
            subprocess.Popen(["open", flag])
            return True
        subprocess.Popen(["xdg-open", target])  # pragma: no cover - Linux
        return True
    except OSError:
        return False


def shorten_path(path: Path | str, *, parts: int = 3, ellipsis: str = "…") -> str:
    """Compact a path for table cells while keeping its most specific part.

    ``C:\\Users\\alex\\AppData\\Local\\Temp\\Chrome\\Cache`` becomes
    ``…\\Temp\\Chrome\\Cache``.  Paths with few components are returned unchanged.
    """
    text = str(path)
    normalised = text.replace("/", "\\")
    components = [component for component in normalised.split("\\") if component]
    if len(components) <= parts + (1 if normalised[:2].endswith(":") else 0):
        return text
    return f"{ellipsis}\\" + "\\".join(components[-parts:])


def app_version() -> str:
    return __version__
