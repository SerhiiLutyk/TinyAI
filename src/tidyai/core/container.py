"""Dependency container wiring infrastructure into the UI.

Pages receive a single :class:`Services` object.  This keeps constructors small
and makes every service replaceable in tests (configuration, database, scanner,
AI provider, clock...).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from tidyai.core.config import AppConfig, ConfigStore
from tidyai.core.db import Database
from tidyai.core.events import EventBus


@dataclass
class Services:
    store: ConfigStore
    db: Database
    bus: EventBus = field(default_factory=EventBus)
    # Optional injection points used by tests and the demo/screenshot scripts.
    collector: object | None = None
    startup_loader: Callable[..., Any] | None = None
    cleaner: object | None = None

    @property
    def config(self) -> AppConfig:
        return self.store.config

    def refresh(self) -> AppConfig:
        return self.store.load()

    def save(self, config: AppConfig | None = None) -> None:
        self.store.save(config)
