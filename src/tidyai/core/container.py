"""Dependency container wiring infrastructure into the UI.

Pages receive a single :class:`Services` object.  This keeps constructors small
and makes every service replaceable in tests (configuration, database, scanner,
AI provider, clock...).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, cast

from loguru import logger

from tidyai.core import paths
from tidyai.core.config import AppConfig, ConfigStore
from tidyai.core.db import Database
from tidyai.core.events import EventBus
from tidyai.core.i18n import configure

if TYPE_CHECKING:
    from pathlib import Path

    from tidyai.ai.advisor import AiAdvisor
    from tidyai.ml import ModelService
    from tidyai.safety import RiskLevel
    from tidyai.system.hardware import SystemInfoCollector
    from tidyai.system.processes import ProcessInfo
    from tidyai.system.startup import StartupEntry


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
    optimizer: object | None = None
    process_loader: Callable[..., Any] | None = None
    local_server: object | None = None
    analyzer: object | None = None
    apps: object | None = None
    app_closer: Callable[[str], int] | None = None
    memory_reader: Callable[..., Any] | None = None
    memory_cleaner: Callable[..., Any] | None = None
    autostart_registry: object | None = None
    #: Starts another copy of TidyAI with these flags (window / tray mode).
    switcher: Callable[[list[str]], bool] | None = None
    _advisor_cache: tuple[tuple[object, ...], AiAdvisor] | None = None
    #: The locally trained model; created on first use.
    model: object | None = None
    admin_checker: Callable[[], bool] | None = None
    elevator: Callable[[], bool] | None = None

    @property
    def config(self) -> AppConfig:
        return self.store.config

    def refresh(self) -> AppConfig:
        return self.store.load()

    def save(self, config: AppConfig | None = None) -> None:
        self.store.save(config)

    def get_advisor(self) -> AiAdvisor:
        """The injected advisor (tests, demos) or one built from settings.

        The same instance is reused until the settings change, so repeated
        questions come from its cache and connections stay open.
        """
        if self.advisor is not None:
            return cast("AiAdvisor", self.advisor)
        llm = self.config.llm
        signature = (
            llm.model_dump_json(),
            self.config.privacy.model_dump_json(),
            hash(self.store.get_api_key(llm.provider)),
        )
        if self._advisor_cache is None or self._advisor_cache[0] != signature:
            if self._advisor_cache is not None:
                close = getattr(self._advisor_cache[1].provider, "close", None)
                if callable(close):
                    close()
            self._advisor_cache = (signature, self.build_advisor())
        return self._advisor_cache[1]

    def get_model(self) -> ModelService:
        if self.model is None:
            from tidyai.ml import ModelService  # noqa: PLC0415
            from tidyai.ml.harvest import harvest  # noqa: PLC0415

            self.model = ModelService(self.db, harvest=harvest)
        return cast("ModelService", self.model)

    def model_opinion(self, path: Path, size_bytes: int) -> tuple[RiskLevel, float] | None:
        """The local model's view, if the user switched it on and it is sure."""
        if not self.config.ml.enabled:
            return None
        return self.get_model().opinion(path, size_bytes)

    def get_collector(self) -> SystemInfoCollector:
        if self.collector is None:
            from tidyai.system.hardware import SystemInfoCollector  # noqa: PLC0415

            self.collector = SystemInfoCollector()
        return cast("SystemInfoCollector", self.collector)

    def startup_entries(self, **kwargs: Any) -> list[StartupEntry]:
        loader = self.startup_loader
        if loader is None:
            from tidyai.system.startup import collect_startup_entries  # noqa: PLC0415

            loader = collect_startup_entries
        return cast("list[StartupEntry]", loader(**kwargs))

    def top_processes(self, limit: int = 8) -> list[ProcessInfo]:
        loader = self.process_loader
        if loader is None:
            from tidyai.actions.processes import sample_processes  # noqa: PLC0415

            loader = sample_processes
        return cast("list[ProcessInfo]", loader(limit))

    def capture_baseline(self) -> None:
        """Record "before" metrics once, ahead of the first change.  Best effort."""
        try:
            if self.db.first_metrics("before") is not None:
                return
            from tidyai.reports.data import capture_metrics  # noqa: PLC0415

            snapshot = self.get_collector().collect_static()
            entries = self.startup_entries(include_tasks=False, check_exists=False)
            self.db.add_metrics("before", capture_metrics(snapshot, entries))
        except Exception:
            logger.exception("Could not capture baseline metrics")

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


def build_services() -> Services:
    """The real services, from the user's settings and database."""
    paths.ensure_dirs()
    store = ConfigStore()
    config = store.load()
    configure(config.ui.language)
    return Services(store=store, db=Database())
