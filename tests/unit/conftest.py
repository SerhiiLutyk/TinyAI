"""Fixtures for the safety-layer tests.

Every fixture builds a *fake* Windows layout below ``tmp_path`` so tests never
touch the real system.  The policy under test is pointed at that layout via
``SystemPaths``; nothing here reads or mutates real OS directories.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest

from tidyai.safety import SafetyPolicy, SystemPaths


@dataclass(frozen=True)
class FakeSystem:
    root: Path
    windows: Path
    program_files: tuple[Path, ...]
    program_data: Path
    profile: Path
    temp: Path

    @property
    def appdata(self) -> Path:
        return self.profile / "AppData"

    @property
    def paths(self) -> SystemPaths:
        return SystemPaths(
            windows_dir=self.windows,
            program_files=self.program_files,
            program_data=self.program_data,
            user_profile=self.profile,
        )


@pytest.fixture
def fake_system(tmp_path: Path) -> FakeSystem:
    root = tmp_path / "FakeDrive"
    windows = root / "Windows"
    program_files = (root / "Program Files", root / "Program Files (x86)")
    program_data = root / "ProgramData"
    profile = root / "Users" / "tester"
    temp = profile / "AppData" / "Local" / "Temp"
    for directory in (windows, *program_files, program_data, profile, temp):
        directory.mkdir(parents=True, exist_ok=True)
    return FakeSystem(
        root=root,
        windows=windows,
        program_files=program_files,
        program_data=program_data,
        profile=profile,
        temp=temp,
    )


@pytest.fixture
def policy(fake_system: FakeSystem) -> SafetyPolicy:
    instance = SafetyPolicy(system=fake_system.paths)
    decision = instance.add_root(fake_system.temp)
    assert decision.accepted, decision.reason
    return instance
