"""Theme setup: Fluent dark/light modes, accent colour and typography.

The visual language follows Windows 11: rounded cards, 8px spacing grid,
subtle borders, one accent colour.  All colours that are not part of the Fluent
theme live here so pages stay declarative.
"""

from __future__ import annotations

from typing import Final

from PySide6.QtGui import QColor, QFont, QFontDatabase
from qfluentwidgets import Theme, isDarkTheme, setTheme, setThemeColor

from tidyai.core.config import AppConfig

# 8px spacing grid -----------------------------------------------------------
SPACE_XS: Final = 4
SPACE_S: Final = 8
SPACE_M: Final = 16
SPACE_L: Final = 24
SPACE_XL: Final = 32
SPACE_2XL: Final = 48

RADIUS_S: Final = 8
RADIUS_M: Final = 12
RADIUS_L: Final = 16

RISK_COLORS: Final[dict[str, str]] = {
    "safe": "#2E9E5B",
    "review": "#C98A1B",
    "keep": "#A33A3A",
}

RISK_ICONS: Final[dict[str, str]] = {
    "safe": "✓",
    "review": "!",
    "keep": "✕",
}

PAGE_PADDING: Final = 32


def apply_theme(config: AppConfig) -> None:
    mapping = {"dark": Theme.DARK, "light": Theme.LIGHT, "system": Theme.AUTO}
    setTheme(mapping.get(config.ui.theme, Theme.DARK))
    setThemeColor(QColor(config.ui.accent_color))


def preferred_font() -> QFont:
    families = set(QFontDatabase.families())
    for name in ("Segoe UI Variable Text", "Segoe UI Variable", "Segoe UI"):
        if name in families:
            font = QFont(name, 10)
            font.setHintingPreference(QFont.HintingPreference.PreferDefaultHinting)
            return font
    return QFontDatabase.systemFont(QFontDatabase.SystemFont.GeneralFont)


def is_dark() -> bool:
    return isDarkTheme()


def card_background() -> str:
    return "rgba(255, 255, 255, 0.045)" if is_dark() else "rgba(255, 255, 255, 0.86)"


def card_border() -> str:
    return "rgba(255, 255, 255, 0.09)" if is_dark() else "rgba(15, 25, 35, 0.08)"


def subtle_text() -> str:
    return "#9AA6B2" if is_dark() else "#5B6672"


def accent_text() -> str:
    return "#4FD1C5" if is_dark() else "#087F7F"
