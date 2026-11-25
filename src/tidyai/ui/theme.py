"""Design system: palettes, one application stylesheet and typography.

Widgets declare *what they are* (``objectName`` or a ``role`` property) and the
stylesheet below decides how that looks, so switching between dark and light or
changing the accent colour restyles every page immediately.  Custom-painted
widgets read :func:`color` at paint time.
"""

from __future__ import annotations

from typing import Final

from PySide6.QtGui import QColor, QFont, QFontDatabase
from PySide6.QtWidgets import QApplication, QWidget
from qfluentwidgets import Theme, isDarkTheme, setTheme, setThemeColor, themeColor

from tidyai.core.config import AppConfig

# 8px spacing grid -----------------------------------------------------------
SPACE_XS: Final = 4
SPACE_S: Final = 8
SPACE_M: Final = 16
SPACE_L: Final = 24
SPACE_XL: Final = 32
SPACE_2XL: Final = 48

RADIUS_S: Final = 10
RADIUS_M: Final = 16
RADIUS_L: Final = 22

PAGE_PADDING: Final = 32

RISK_COLORS: Final[dict[str, str]] = {
    "safe": "#22C55E",
    "review": "#F59E0B",
    "keep": "#EF4444",
}

RISK_ICONS: Final[dict[str, str]] = {
    "safe": "✓",
    "review": "!",
    "keep": "✕",
}

NEUTRAL: Final = "#8B95A7"

ACCENT_PRESETS: Final[tuple[str, ...]] = (
    "#3B82F6",
    "#14B8A6",
    "#8B5CF6",
    "#EC4899",
    "#F97316",
    "#22C55E",
)

_PALETTES: Final[dict[bool, dict[str, str]]] = {
    True: {
        "bg": "#0E1116",
        "surface": "#161B23",
        "surface_alt": "#1C222C",
        "border": "#252D39",
        "border_strong": "#35404F",
        "text": "#EDF1F7",
        "muted": "#93A0B4",
        "track": "#262E3A",
    },
    False: {
        "bg": "#F3F5F9",
        "surface": "#FFFFFF",
        "surface_alt": "#F5F7FB",
        "border": "#E3E8F0",
        "border_strong": "#CBD4E1",
        "text": "#111827",
        "muted": "#5B677A",
        "track": "#E6EAF2",
    },
}


def is_dark() -> bool:
    return bool(isDarkTheme())


def color(name: str) -> str:
    """A palette colour for the active theme; ``accent``/``accent2`` included."""
    if name == "accent":
        return str(themeColor().name())
    if name == "accent2":
        # A neighbouring hue gives gradients depth without a second setting.
        base = themeColor()
        hue = (base.hslHue() + 38) % 360 if base.hslHue() >= 0 else 0
        return str(QColor.fromHsl(hue, base.hslSaturation(), base.lightness()).name())
    return _PALETTES[is_dark()][name]


def rgba(hex_color: str, alpha: float) -> str:
    value = QColor(hex_color)
    return f"rgba({value.red()}, {value.green()}, {value.blue()}, {int(alpha * 255)})"


def accent_text() -> str:
    """Accent adjusted for readable text on the current background."""
    base = QColor(color("accent"))
    return str((base.lighter(118) if is_dark() else base.darker(135)).name())


def subtle_text() -> str:
    return color("muted")


def build_stylesheet() -> str:
    p = _PALETTES[is_dark()]
    accent = color("accent")
    risk = "".join(
        f'QLabel[risk="{name}"] {{ color: {value}; background: {rgba(value, 0.14)};'
        f" border: 1px solid {rgba(value, 0.35)}; }}"
        for name, value in (*RISK_COLORS.items(), ("neutral", NEUTRAL), ("accent", accent))
    )
    return f"""
    QFrame#card {{
        background: {p["surface"]};
        border: 1px solid {p["border"]};
        border-radius: {RADIUS_M}px;
    }}
    QFrame#card[hoverable="true"]:hover {{ border-color: {rgba(accent, 0.55)}; }}
    QFrame#card[selected="true"] {{
        border-color: {rgba(accent, 0.75)};
        background: {rgba(accent, 0.07)};
    }}
    QFrame#inset {{
        background: {p["surface_alt"]};
        border: 1px solid {p["border"]};
        border-radius: {RADIUS_S}px;
    }}
    QFrame#bubbleUser {{
        background: {rgba(accent, 0.18)};
        border: 1px solid {rgba(accent, 0.40)};
        border-radius: {RADIUS_M}px;
    }}
    QFrame#bubbleAi {{
        background: {p["surface"]};
        border: 1px solid {p["border"]};
        border-radius: {RADIUS_M}px;
    }}
    QLabel[role] {{ background: transparent; color: {p["text"]}; }}
    QLabel[role="display"] {{ font-size: 40px; font-weight: 700; }}
    QLabel[role="title"] {{ font-size: 28px; font-weight: 700; }}
    QLabel[role="metric"] {{ font-size: 23px; font-weight: 700; }}
    QLabel[role="heading"] {{ font-size: 17px; font-weight: 600; }}
    QLabel[role="strong"] {{ font-size: 14px; font-weight: 600; }}
    QLabel[role="body"] {{ font-size: 14px; }}
    QLabel[role="muted"] {{ font-size: 13px; color: {p["muted"]}; }}
    QLabel[role="caption"] {{ font-size: 12px; color: {p["muted"]}; }}
    QLabel[role="overline"] {{
        font-size: 11px; font-weight: 700; color: {p["muted"]}; letter-spacing: 1px;
    }}
    QLabel[role="accent"] {{ font-size: 12px; font-weight: 600; color: {accent_text()}; }}
    QLabel[risk] {{
        border-radius: 10px; padding: 2px 10px; font-size: 11px; font-weight: 600;
    }}
    {risk}
    QScrollArea#pageScroll, QWidget#pageContent, QWidget#transparent {{
        background: transparent; border: none;
    }}
    """


def apply_theme(config: AppConfig) -> None:
    mapping = {"dark": Theme.DARK, "light": Theme.LIGHT, "system": Theme.AUTO}
    setTheme(mapping.get(config.ui.theme, Theme.DARK))
    setThemeColor(QColor(config.ui.accent_color))
    refresh_stylesheet()


def refresh_stylesheet() -> None:
    app = QApplication.instance()
    if isinstance(app, QApplication):
        app.setStyleSheet(build_stylesheet())
        for widget in app.allWidgets():
            # Item views overload update(); call the plain QWidget repaint.
            QWidget.update(widget)


def preferred_font() -> QFont:
    families = set(QFontDatabase.families())
    for name in ("Segoe UI Variable Text", "Segoe UI Variable", "Segoe UI"):
        if name in families:
            font = QFont(name, 10)
            font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
            return font
    return QFontDatabase.systemFont(QFontDatabase.SystemFont.GeneralFont)
