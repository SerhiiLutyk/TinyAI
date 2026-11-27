"""Level colours, free of the component library so the tray mode can use them."""

from __future__ import annotations

from typing import Final

RISK_COLORS: Final[dict[str, str]] = {
    "safe": "#22C55E",
    "review": "#F59E0B",
    "keep": "#EF4444",
}


def level_color(percent: float) -> str:
    """Green, orange from 70% and red from 90%, like Mem Reduct."""
    if percent >= 90:
        return RISK_COLORS["keep"]
    return RISK_COLORS["review"] if percent >= 70 else RISK_COLORS["safe"]
