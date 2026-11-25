"""Dependency container wiring infrastructure into the UI.

Pages receive a single :class:`Services` object.  This keeps constructors small
and makes every service replaceable in tests (configuration, database, scanner,
AI provider, clock...).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from tidyai.core.config import AppConfig, ConfigStore
from tidyai.core.db import Database
from tidyai.core.events import EventBus

if TYPE_CHECKING:
    from tidyai.ai.advisor import AiAdvisor


@dataclass
class Services:
    store: ConfigStore
    db: Database
    bus: EventBus = field(default_factory=EventBus)
    # Optional injection points used by tests and the demo/screenshot scripts.
    collector: object | None = None
    startup_loader: Callable[..., Any] | None = None
    cleaner: object | None = None
    advisor: object | None = None

    @property
    def config(self) -> AppConfig:
        return self.store.config

    def refresh(self) -> AppConfig:
        return self.store.load()

    def save(self, config: AppConfig | None = None) -> None:
        self.store.save(config)

    def build_advisor(self) -> AiAdvisor:
        """Construct the AI advisor for the current configuration.

        Imported lazily so the core package stays free of AI dependencies and
        tests can inject a fake advisor via :attr:`advisor`.
        """
        from tidyai.ai import AiAdvisor, resolve_provider  # noqa: PLC0415

        llm = self.config.llm
        provider, reason = resolve_provider(llm, self.store.get_api_key(llm.provider))
        return AiAdvisor(
            self.db,
            provider,
            llm=llm,
            privacy=self.config.privacy,
            degraded_reason=reason,
        )
