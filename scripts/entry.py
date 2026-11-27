"""Frozen-application entry point used by PyInstaller."""

from __future__ import annotations

from tidyai.launch import main

if __name__ == "__main__":
    raise SystemExit(main())
