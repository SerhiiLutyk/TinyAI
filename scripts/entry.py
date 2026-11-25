"""Frozen-application entry point used by PyInstaller."""

from __future__ import annotations

from tidyai.app import main

if __name__ == "__main__":
    raise SystemExit(main())
