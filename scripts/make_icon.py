"""Rasterise the SVG brand mark into ``ui/assets/tidyai.ico`` for the executable."""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def main() -> int:
    from PySide6.QtWidgets import QApplication  # noqa: PLC0415

    from tidyai.ui.icons import ASSETS_DIR, brand_pixmap  # noqa: PLC0415

    app = QApplication.instance() or QApplication([])
    target = ASSETS_DIR / "tidyai.ico"
    if not brand_pixmap(256).save(str(target), "ICO"):
        print("Qt could not write the ICO file")
        return 1
    print(f"written {target}")
    del app
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
