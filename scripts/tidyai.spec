# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec: one windowed ``TidyAI.exe``.  Run via build_exe.ps1."""

import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).parent
SRC = ROOT / "src"

datas = [
    (str(SRC / "tidyai" / "core" / "locales"), "tidyai/core/locales"),
    (str(SRC / "tidyai" / "ui" / "assets"), "tidyai/ui/assets"),
    (str(SRC / "tidyai" / "ai" / "prompts"), "tidyai/ai/prompts"),
]
datas += collect_data_files("qfluentwidgets")

hidden = collect_submodules("keyring.backends") + collect_submodules("reportlab.graphics.barcode")
hidden += ["wmi", "win32timezone", "pythoncom", "pywintypes"]

analysis = Analysis(
    [str(ROOT / "scripts" / "entry.py")],
    pathex=[str(SRC)],
    datas=datas,
    hiddenimports=hidden,
    excludes=["tkinter", "pytest", "mypy", "ruff"],
    noarchive=False,
)
archive = PYZ(analysis.pure)
# TIDYAI_ONEDIR=1 builds a folder instead of one file: nothing has to be
# unpacked at every launch, so the application starts much sooner.
ONEDIR = os.environ.get("TIDYAI_ONEDIR") == "1"
ICON = str(SRC / "tidyai" / "ui" / "assets" / "tidyai.ico")

if ONEDIR:
    exe = EXE(
        archive,
        analysis.scripts,
        [],
        exclude_binaries=True,
        name="TidyAI",
        icon=ICON,
        console=False,
        upx=False,
    )
    COLLECT(exe, analysis.binaries, analysis.datas, name="TidyAI-fast", upx=False)
else:
    exe = EXE(
        archive,
        analysis.scripts,
        analysis.binaries,
        analysis.datas,
        [],
        name="TidyAI",
        icon=ICON,
        console=False,
        upx=False,
    )
