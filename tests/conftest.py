"""Pytest configuration and shared fixtures.

Safety rule for the test suite: no test may touch anything outside its own
``tmp_path``.  The autouse fixture below redirects the application data
directory into a temporary location and enables a filesystem guard that records
every destructive call.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("TIDYAI_TESTING", "1")
os.environ.setdefault("TIDYAI_OFFLINE", "1")

from tests.support import FakeCollector, fake_startup_loader
from tidyai.core.config import ConfigStore, InMemorySecretStore
from tidyai.core.container import Services
from tidyai.core.db import Database


@pytest.fixture(autouse=True)
def isolated_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Point TidyAI at a throw-away data directory for every test."""
    data = tmp_path / "appdata"
    data.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("TIDYAI_DATA_DIR", str(data))
    monkeypatch.setenv("TIDYAI_TESTING", "1")
    monkeypatch.setenv("TIDYAI_OFFLINE", "1")
    yield data


@pytest.fixture
def secrets() -> InMemorySecretStore:
    return InMemorySecretStore()


@pytest.fixture
def store(tmp_path: Path, secrets: InMemorySecretStore) -> ConfigStore:
    return ConfigStore(path=tmp_path / "config.json", secrets=secrets)


@pytest.fixture
def db(tmp_path: Path) -> Database:
    return Database(path=tmp_path / "test.sqlite3")


@pytest.fixture
def services(store: ConfigStore, db: Database) -> Services:
    store.load()
    return Services(
        store=store,
        db=db,
        collector=FakeCollector(),
        startup_loader=fake_startup_loader,
    )


@pytest.fixture
def fake_tree(tmp_path: Path) -> Path:
    """A small deterministic file tree used by integration tests."""
    root = tmp_path / "home"
    (root / "Downloads").mkdir(parents=True)
    (root / "Cache").mkdir()
    (root / "EmptyFolder").mkdir()
    (root / "Downloads" / "big.bin").write_bytes(b"x" * 4096)
    (root / "Downloads" / "small.txt").write_text("hello", encoding="utf-8")
    (root / "Cache" / "a.tmp").write_bytes(b"a" * 1024)
    (root / "Cache" / "b.tmp").write_bytes(b"b" * 2048)
    shutil.copyfile(root / "Downloads" / "small.txt", root / "Downloads" / "small-copy.txt")
    return root
