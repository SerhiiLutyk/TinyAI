"""Dependency container wiring infrastructure into the UI.

Pages receive a single :class:`Services` object.  This keeps constructors small
and makes every service replaceable in tests (configuration, database, scanner,
AI provider, clock...).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from tidyai.core.config import AppConfig, ConfigStore
from tidyai.core.db import Database
from tidyai.core.events import EventBus


@dataclass
class Services:
    store: ConfigStore
    db: Database
    bus: EventBus = field(default_factory=EventBus)

    @property
    def config(self) -> AppConfig:
        return self.store.config

    def refresh(self) -> AppConfig:
        return self.store.load()

    def save(self, config: AppConfig | None = None) -> None:
        self.store.save(config)
