"""SMART health via WMI's storage failure-prediction provider.

Windows exposes ``MSStorageDriver_FailurePredictStatus`` under ``root\\wmi``.
Reading it usually requires administrator rights; when unavailable we report
``unknown`` rather than guessing.  Results are cached briefly because the query
is relatively expensive and health does not change second to second.
"""

from __future__ import annotations

import time

from loguru import logger

from tidyai.system.models import SmartStatus
from tidyai.system.wmi import query_wmi

_CACHE_TTL_S = 300.0
_cache: tuple[float, SmartStatus] | None = None


def _query_status() -> SmartStatus:
    rows = query_wmi(
        "MSStorageDriver_FailurePredictStatus",
        ["InstanceName", "PredictFailure", "Reason"],
        namespace="root\\wmi",
    )
    if not rows:
        return "unknown"
    predictions: list[bool] = []
    for row in rows:
        value = row.get("PredictFailure")
        if value is None:
            continue
        predictions.append(bool(value))
    if not predictions:
        return "unknown"
    if any(predictions):
        logger.warning("SMART reports an imminent disk failure")
        return "failing"
    return "ok"


def smart_overview(*, refresh: bool = False) -> SmartStatus:
    """Return the worst SMART status reported by any physical disk."""
    global _cache
    now = time.monotonic()
    if not refresh and _cache is not None and now - _cache[0] < _CACHE_TTL_S:
        return _cache[1]
    status = _query_status()
    _cache = (now, status)
    return status


def reset_cache() -> None:
    """Test helper."""
    global _cache
    _cache = None
