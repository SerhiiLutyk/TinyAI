"""Local model support against a fake Ollama server (no network, no GPU)."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from pytestqt.qtbot import QtBot

import tidyai.ui.widgets.local_model as card_module
from tests.support import FakeCollector, make_snapshot
from tidyai.ai import AiAdvisor, Candidate, ProviderError, create_provider, recommend_model
from tidyai.ai.local import (
    OllamaProvider,
    OllamaServer,
    PullProgress,
    schema_for,
    system_for,
)
from tidyai.ai.plan import PlanContext, StartupFact, build_chat_prompt
from tidyai.core.config import LLMConfig, PrivacyConfig
from tidyai.core.container import Services
from tidyai.core.db import Database
from tidyai.ui.main_window import MainWindow

GB = 1024**3


def client(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def offline(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("refused", request=request)


def ollama(handler: Callable[[httpx.Request], httpx.Response]) -> OllamaProvider:
    return OllamaProvider(model="gemma3:1b", client=client(handler))


@pytest.mark.parametrize(
    ("ram", "vram", "model", "runs_on"),
    [
        (16, 12288, "gemma3:12b", "gpu"),
        (8, 6144, "gemma3:4b", "gpu"),
        (16, 0, "gemma3:4b", "cpu"),
        (8, 0, "gemma3:1b", "cpu"),
        (4, 512, "gemma3:1b", "cpu"),
    ],
)
def test_model_fits_the_hardware(ram: int, vram: int, model: str, runs_on: str) -> None:
    choice = recommend_model(ram * GB, vram)
    assert (choice.name, choice.runs_on) == (model, runs_on)


def test_factory_needs_no_key_and_stays_local() -> None:
    config = LLMConfig(provider="ollama", model="gemma3:1b", offline_mode=True)
    assert isinstance(create_provider(config, None), OllamaProvider)
    remote = config.model_copy(update={"base_url": "http://example.com:11434"})
    assert create_provider(remote, None).name == "mock"  # offline mode wins


def test_review_request_is_constrained_and_batched(db: Database) -> None:
    sent: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        sent.update(json.loads(request.content))
        data = json.loads(sent["messages"][1]["content"])
        verdicts = [
            {"id": c["id"], "risk": "review", "reason": "r", "confidence": 0.5}
            for c in data["candidates"]
        ]
        body = {"summary": "ok", "verdicts": verdicts, "suggestions": []}
        return httpx.Response(
            200,
            json={"message": {"content": json.dumps(body)}, "eval_count": 9},
        )

    advisor = AiAdvisor(db, ollama(handler), llm=LLMConfig(), privacy=PrivacyConfig())
    assert advisor.offline
    candidates = [Candidate(id=f"c{i}", label="Cache") for i in range(60)]
    advice = advisor.analyze(candidates)
    assert advice.used
    assert len(advice.verdicts) == 60  # the rest keep their rule verdict
    assert len(json.loads(sent["messages"][1]["content"])["candidates"]) == 25
    assert sent["stream"] is False
    assert sent["format"]["properties"]["verdicts"]["minItems"] == 25


def test_schema_follows_the_task() -> None:
    prompt = build_chat_prompt("hi", {})
    assert "answer" in schema_for(prompt)["properties"]
    repaired = AiAdvisor._repair_prompt(prompt, "bad")
    assert "answer" in schema_for(repaired)["properties"]


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(404),
        httpx.Response(500),
        httpx.Response(200, text="nope"),
        httpx.Response(200, json={"message": {"content": " "}}),
    ],
)
def test_provider_errors(response: httpx.Response) -> None:
    with pytest.raises(ProviderError):
        ollama(lambda _request: response).complete(build_chat_prompt("q", {}))


def test_without_ollama_the_rules_still_answer(db: Database) -> None:
    advisor = AiAdvisor(db, ollama(offline), llm=LLMConfig(), privacy=PrivacyConfig())
    answer = advisor.ask("why slow?", {"ram_used_pct": 50})
    assert answer.provider == "rules"
    assert answer.text
    assert advisor.analyze([Candidate(id="a", label="Cache")]).used is False


def test_server_status() -> None:
    tags = {"models": [{"name": "gemma3:1b"}, {"name": "llama3:latest"}]}
    status = OllamaServer(client=client(lambda _r: httpx.Response(200, json=tags))).status()
    assert status.running
    assert status.has("gemma3:1b") and status.has("llama3")
    assert not status.has("gemma3:4b")
    assert not OllamaServer(client=client(offline)).status().running


def _stream(*rows: dict[str, Any]) -> OllamaServer:
    body = "\n".join(json.dumps(row) for row in rows) + "\n\n"
    return OllamaServer(client=client(lambda _r: httpx.Response(200, text=body)))


def test_pull_reports_progress_and_failures() -> None:
    seen: list[PullProgress] = []
    server = _stream({"status": "pulling", "completed": 5, "total": 10}, {"status": "success"})
    assert server.pull("m", progress=seen.append)
    assert seen[0].completed == 5
    assert not server.pull("m", should_stop=lambda: True)
    for broken in (
        _stream({"error": "no space"}),
        _stream({"status": "pulling"}),
        OllamaServer(client=client(offline)),
        OllamaServer(client=client(lambda _r: httpx.Response(500))),
    ):
        with pytest.raises(ProviderError):
            broken.pull("m")


class FakeServer:
    def __init__(self) -> None:
        self.running = False
        self.models: tuple[str, ...] = ()

    def status(self) -> Any:
        return card_module.LocalStatus(self.running, self.models)

    def pull(self, model: str, **_: object) -> bool:
        self.models = (model,)
        return True


@pytest.mark.ui
def test_settings_card_on_a_pc_without_graphics(
    qtbot: QtBot, services: Services, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Confirm:
        def __init__(self, *args: object) -> None:
            pass

        def exec(self) -> bool:
            return True

    monkeypatch.setattr(card_module, "MessageBox", Confirm)
    snapshot = make_snapshot().model_copy(update={"gpus": []})
    services.collector = FakeCollector(snapshot)
    server = FakeServer()
    services.local_server = server
    window = MainWindow(services)
    qtbot.addWidget(window)
    window.show()
    # The application starts and shows data with no graphics card at all.
    qtbot.waitUntil(lambda: window.dashboard_page._snapshot is not None, timeout=3000)
    assert window.dashboard_page.gpu_card.title_value.text()

    window.show_page("settings")
    settings = window.settings_page
    card = settings.local_card
    settings.provider_combo.setCurrentIndex(1)
    assert services.config.llm.provider == "ollama"
    assert not settings.key_edit.isEnabled()
    qtbot.waitUntil(lambda: card._status is not None and not card._busy, timeout=3000)
    assert card.install_button.isVisibleTo(card)
    assert "gemma3:4b" in card.recommend_label.text()

    server.running = True
    card.refresh()
    qtbot.waitUntil(lambda: not card._busy, timeout=3000)
    assert card.download_button.isVisibleTo(card)
    card.download()
    qtbot.waitUntil(lambda: not card._busy and card.use_button.isVisibleTo(card), timeout=3000)
    assert services.config.llm.model == "gemma3:4b"


@pytest.mark.parametrize(("language", "name"), [("uk", "Ukrainian"), ("en", "English")])
def test_answer_language_is_restated(language: str, name: str) -> None:
    prompt = build_chat_prompt("q", {}, language=language)
    assert f"in {name}." in system_for(prompt)


def test_local_plan_is_completed_by_rules(db: Database) -> None:
    body = {"message": {"content": json.dumps({"summary": "s", "actions": []})}}
    provider = ollama(lambda _request: httpx.Response(200, json=body))
    advisor = AiAdvisor(db, provider, llm=LLMConfig(), privacy=PrivacyConfig())
    plan = advisor.plan(PlanContext(mode="performance"))
    assert plan.used_ai
    assert plan.summary == "s"
    assert plan.actions


def test_rules_do_not_override_a_stated_goal(db: Database) -> None:
    body = {"message": {"content": json.dumps({"summary": "s", "actions": []})}}
    provider = ollama(lambda _request: httpx.Response(200, json=body))
    advisor = AiAdvisor(db, provider, llm=LLMConfig(), privacy=PrivacyConfig())
    context = PlanContext(
        mode="performance",
        goal="faster boot but keep Discord",
        startup=(StartupFact("s_1", "Discord", impact="high"),),
        categories=("temp",),
    )
    kinds = {action.type.value for action in advisor.plan(context).actions}
    assert not kinds & {"disable_startup_entry", "clear_category", "suggest_manual"}
