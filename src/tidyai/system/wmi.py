"""Thin, fault-tolerant wrappers around WMI, PowerShell and the registry."""

from __future__ import annotations

import json
import subprocess
from typing import Any

from loguru import logger

from tidyai.core.utils import is_windows

CREATE_NO_WINDOW = 0x08000000


def query_wmi(
    klass: str,
    fields: list[str],
    namespace: str = "root\\cimv2",
) -> list[dict[str, Any]] | None:
    """Run a WMI query.  Returns ``None`` when WMI is unavailable."""
    if not is_windows():
        return None
    try:
        import wmi  # noqa: PLC0415

        client = wmi.WMI(namespace=namespace)
        rows = client.query(f"SELECT {', '.join(fields)} FROM {klass}")
        result: list[dict[str, Any]] = []
        for row in rows:
            item: dict[str, Any] = {}
            for field_name in fields:
                try:
                    item[field_name] = getattr(row, field_name)
                except Exception:
                    item[field_name] = None
            result.append(item)
        return result
    except Exception as exc:
        logger.debug("WMI query failed for {}: {}", klass, exc)
        return None


def powershell_json(script: str, *, timeout: float = 20.0) -> Any | None:
    """Execute a PowerShell snippet that prints JSON and parse it."""
    if not is_windows():
        return None
    command = [
        "powershell",
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-Command",
        "$ErrorActionPreference='SilentlyContinue'; "
        "[Console]::OutputEncoding=[Text.Encoding]::UTF8; " + script,
    ]
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("PowerShell fallback failed: {}", exc)
        return None
    text = (completed.stdout or "").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        logger.debug("PowerShell returned non-JSON output")
        return None


def registry_value(root: str, path: str, name: str) -> str | None:
    """Read a registry string value; ``root`` is a ``winreg`` constant name."""
    if not is_windows():
        return None
    try:
        import winreg  # noqa: PLC0415

        with winreg.OpenKey(getattr(winreg, root), path) as handle:
            value, _ = winreg.QueryValueEx(handle, name)
            return str(value)
    except OSError:
        return None


def as_list(payload: Any) -> list[dict[str, Any]]:
    """Normalise PowerShell output (object vs array) to a list."""
    if isinstance(payload, dict):
        return [payload]
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    return []
