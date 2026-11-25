"""Optimizer plans and assistant chat: prompts, parsing and offline rules.

The model may only *propose*.  Every proposed action is parsed one by one with
the strict :class:`~tidyai.safety.ActionRequest` schema; anything malformed or
outside the whitelist is dropped here and validated again before execution.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from tidyai.ai.prompt import Prompt, current_username, load_template, scrub_text
from tidyai.core.config import PrivacyConfig
from tidyai.safety import ActionRequest

OptimizeMode = Literal["performance", "balanced", "quality"]
MAX_ACTIONS = 25

POWER_PLAN_FOR_MODE: dict[str, str] = {
    "performance": "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c",
    "balanced": "381b4222-f694-41f0-9685-ff5bb260df2e",
    "quality": "381b4222-f694-41f0-9685-ff5bb260df2e",
}


@dataclass(frozen=True)
class StartupFact:
    id: str
    name: str
    publisher: str = "Unknown"
    impact: str = "low"
    scope: str = "user"


@dataclass(frozen=True)
class ProcessFact:
    name: str
    ram_mb: int = 0
    cpu_pct: float = 0.0


@dataclass(frozen=True)
class PlanContext:
    """Anonymised facts the optimizer is allowed to share with a model."""

    mode: OptimizeMode = "balanced"
    system: Mapping[str, Any] = field(default_factory=dict)
    startup: Sequence[StartupFact] = ()
    processes: Sequence[ProcessFact] = ()
    power_plan: str = ""
    power_plans: Sequence[str] = ()
    categories: Sequence[str] = ()


class RawPlan(BaseModel):
    """Envelope of a plan; individual actions are validated separately."""

    model_config = ConfigDict(extra="forbid")

    summary: str = Field(default="", max_length=600)
    actions: list[Any] = Field(default_factory=list, max_length=100)


class ChatReply(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answer: str = Field(min_length=1, max_length=4000)


class FileReply(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answer: str = Field(min_length=1, max_length=4000)
    verdict: str = Field(default="keep", max_length=16)


@dataclass(frozen=True)
class FileAnswer:
    text: str
    risk: str = "keep"
    used_ai: bool = False
    provider: str = "mock"
    error: str = ""


@dataclass(frozen=True)
class Plan:
    actions: tuple[ActionRequest, ...] = ()
    summary: str = ""
    used_ai: bool = False
    dropped: int = 0
    provider: str = "mock"
    error: str = ""


@dataclass(frozen=True)
class Answer:
    text: str
    used_ai: bool = False
    provider: str = "mock"
    error: str = ""


# -- prompts ------------------------------------------------------------
def build_plan_payload(
    context: PlanContext,
    privacy: PrivacyConfig,
    *,
    language: str = "uk",
    username: str | None = None,
) -> dict[str, Any]:
    name = current_username() if username is None else username
    payload: dict[str, Any] = {
        "task": "optimize",
        "language": language,
        "mode": context.mode,
        "system": dict(context.system),
        "power_plan": context.power_plan,
        "power_plans": list(context.power_plans),
        "categories": list(context.categories),
    }
    if privacy.send_startup_entries:
        payload["startup_entries"] = [
            {
                "id": entry.id,
                "name": scrub_text(entry.name, name, limit=80),
                "publisher": scrub_text(entry.publisher, name, limit=60),
                "impact": entry.impact,
                "scope": entry.scope,
            }
            for entry in list(context.startup)[: privacy.max_candidates]
        ]
    if privacy.send_processes:
        payload["processes_top"] = [
            {
                "name": scrub_text(item.name, name, limit=60),
                "ram_mb": item.ram_mb,
                "cpu_pct": item.cpu_pct,
            }
            for item in list(context.processes)[:10]
        ]
    return payload


def _prompt(template: str, payload: Mapping[str, Any]) -> Prompt:
    user = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return Prompt(system=load_template(template), user=user, candidates=())


def build_plan_prompt(
    context: PlanContext,
    privacy: PrivacyConfig,
    *,
    language: str = "uk",
    username: str | None = None,
) -> Prompt:
    payload = build_plan_payload(context, privacy, language=language, username=username)
    return _prompt("optimize_v1", payload)


def build_chat_prompt(
    question: str,
    context: Mapping[str, Any],
    *,
    language: str = "uk",
    username: str | None = None,
) -> Prompt:
    name = current_username() if username is None else username
    payload = {
        "task": "chat",
        "language": language,
        "question": scrub_text(question, name, limit=600),
        "context": dict(context),
    }
    return _prompt("chat_v1", payload)


def build_explain_prompt(
    item: Mapping[str, Any],
    question: str,
    *,
    history: Sequence[tuple[str, str]] = (),
    language: str = "uk",
    username: str | None = None,
) -> Prompt:
    """A question about one file or folder, with a short conversation history."""
    name = current_username() if username is None else username
    cleaned = {
        # "rule_note" is TidyAI's own text; scrubbing would mangle commands in it.
        key: scrub_text(value, name, limit=400)
        if isinstance(value, str) and key != "rule_note"
        else value
        for key, value in item.items()
    }
    cleaned["parents"] = [scrub_text(str(part), name, limit=80) for part in item.get("parents", [])]
    payload = {
        "task": "explain",
        "language": language,
        "item": cleaned,
        "history": [
            {
                "question": scrub_text(asked, name, limit=300),
                "answer": scrub_text(answered, name, limit=500),
            }
            for asked, answered in list(history)[-2:]
        ],
        "question": scrub_text(question, name, limit=600),
    }
    return _prompt("explain_v1", payload)


# -- parsing ------------------------------------------------------------
def parse_plan(payload: Mapping[str, Any], *, provider: str) -> Plan:
    """Validate the envelope, then keep only well-formed whitelisted actions."""
    raw = RawPlan.model_validate(dict(payload))
    accepted: list[ActionRequest] = []
    dropped = 0
    for item in raw.actions:
        try:
            accepted.append(ActionRequest.model_validate(item))
        except ValidationError:
            dropped += 1
    dropped += max(0, len(accepted) - MAX_ACTIONS)
    return Plan(
        actions=tuple(accepted[:MAX_ACTIONS]),
        summary=scrub_text(raw.summary, limit=600),
        used_ai=True,
        dropped=dropped,
        provider=provider,
    )


# -- offline rules ------------------------------------------------------
def _text(language: str, uk: str, en: str) -> str:
    return uk if language == "uk" else en


def rule_plan(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Deterministic plan used by the mock provider and as a fallback."""
    language = str(payload.get("language", "uk"))
    mode = str(payload.get("mode", "balanced"))
    system = payload.get("system")
    system = system if isinstance(system, dict) else {}
    actions: list[dict[str, Any]] = []

    wanted_impact = {"performance": {"high", "medium"}, "balanced": {"high"}}.get(mode, set())
    for entry in payload.get("startup_entries", []):
        if not isinstance(entry, dict):
            continue
        if entry.get("scope") == "user" and entry.get("impact") in wanted_impact:
            actions.append(
                {
                    "type": "disable_startup_entry",
                    "target_id": str(entry.get("id", "")),
                    "params": {},
                    "reason": _text(
                        language,
                        "Помітно сповільнює вхід у систему; запустіть вручну, коли знадобиться.",
                        "Slows down sign-in noticeably; start it manually when needed.",
                    ),
                }
            )

    guid = POWER_PLAN_FOR_MODE.get(mode, POWER_PLAN_FOR_MODE["balanced"])
    available = [str(item).lower() for item in payload.get("power_plans", [])]
    if guid in available and str(payload.get("power_plan", "")).lower() != guid:
        actions.append(
            {
                "type": "set_power_plan",
                "target_id": "",
                "params": {"guid": guid},
                "reason": _text(
                    language,
                    "Ця схема живлення відповідає вибраному режиму.",
                    "This power plan matches the selected mode.",
                ),
            }
        )

    for category in payload.get("categories", []):
        if category in ("temp", "browser"):
            actions.append(
                {
                    "type": "clear_category",
                    "target_id": str(category),
                    "params": {},
                    "reason": _text(
                        language,
                        "Тимчасові дані можна безпечно прибрати на сторінці очищення.",
                        "Temporary data can be safely removed on the Cleaner page.",
                    ),
                }
            )

    tips: list[tuple[str, str]] = []
    for disk in system.get("disks", []):
        if isinstance(disk, dict) and float(disk.get("total_gb", 0) or 0) > 0:
            free = 100.0 * float(disk.get("free_gb", 0) or 0) / float(disk["total_gb"])
            if free < 15:
                tips.append(
                    (
                        "Один із дисків майже заповнений. Звільніть щонайменше 15% місця.",
                        "One of your disks is almost full. Free at least 15% of it.",
                    )
                )
                break
    if float(system.get("ram_used_pct", 0) or 0) > 85:
        tips.append(
            (
                "Пам'яті бракує: закрийте важкі програми або вкладки браузера.",
                "Memory is tight: close heavy applications or browser tabs.",
            )
        )
    if mode == "performance":
        tips.append(
            (
                "Увімкніть «Ігровий режим» і оновіть драйвер відеокарти.",
                "Enable Game Mode and update your graphics driver.",
            )
        )
    if mode == "quality":
        tips.append(
            (
                "Для кращої автономності зменште яскравість і частоту оновлення екрана.",
                "For longer battery life lower the brightness and refresh rate.",
            )
        )
    tips.append(
        (
            "Тримайте Windows оновленою через «Центр оновлення».",
            "Keep Windows up to date through Windows Update.",
        )
    )
    for uk, en in tips:
        actions.append(
            {
                "type": "suggest_manual",
                "target_id": "",
                "params": {"text": _text(language, uk, en)},
                "reason": "",
            }
        )
    return {
        "summary": _text(
            language,
            f"Підготовлено рекомендацій: {len(actions)}. Перегляньте їх перед застосуванням.",
            f"{len(actions)} recommendations prepared. Review them before applying.",
        ),
        "actions": actions,
    }


def rule_answer(payload: Mapping[str, Any]) -> dict[str, str]:
    """Keyword-based offline assistant built from the collected summary."""
    language = str(payload.get("language", "uk"))
    question = str(payload.get("question", "")).lower()
    context = payload.get("context")
    context = context if isinstance(context, dict) else {}
    lines: list[str] = []

    def has(*words: str) -> bool:
        return any(word in question for word in words)

    ram = context.get("ram_used_pct")
    disks = context.get("disks") or []
    startup = context.get("startup_count")
    junk = context.get("junk_gb")
    slow = has("повіль", "гальм", "slow", "lag", "швидк")

    if (slow or has("пам", "ram", "memory")) and ram is not None:
        verdict = (
            _text(language, "це багато", "that is high")
            if float(ram) > 80
            else _text(language, "це нормально", "that is fine")
        )
        lines.append(
            _text(
                language,
                f"Зараз зайнято {ram}% оперативної пам'яті — {verdict}.",
                f"{ram}% of memory is in use — {verdict}.",
            )
        )
        top = context.get("processes_top") or []
        if top:
            names = ", ".join(str(item.get("name", "")) for item in top[:3])
            lines.append(
                _text(
                    language,
                    f"Найбільше пам'яті займають: {names}.",
                    f"The biggest memory users are: {names}.",
                )
            )
    if (slow or has("автозап", "startup", "запуск", "boot")) and startup is not None:
        lines.append(
            _text(
                language,
                f"В автозавантаженні {startup} елементів. Вимкніть непотрібні в «Оптимізації».",
                f"There are {startup} startup entries. Disable unneeded ones in the Optimizer.",
            )
        )
    if (slow or has("диск", "місц", "disk", "space", "storage")) and disks:
        for disk in disks[:3]:
            if isinstance(disk, dict):
                lines.append(
                    _text(
                        language,
                        f"Диск {disk.get('type', '')}: вільно {disk.get('free_gb')} ГБ "
                        f"із {disk.get('total_gb')} ГБ.",
                        f"{disk.get('type', '')} disk: {disk.get('free_gb')} GB free "
                        f"of {disk.get('total_gb')} GB.",
                    )
                )
    if (slow or has("смітт", "кеш", "junk", "cache", "temp", "очист", "clean")) and junk:
        lines.append(
            _text(
                language,
                f"Останнє сканування знайшло близько {junk} ГБ кешів і тимчасових файлів.",
                f"The last scan found about {junk} GB of caches and temporary files.",
            )
        )
    if has("тек", "папк", "folder", "що це", "what is"):
        lines.append(
            _text(
                language,
                "Папки з назвами Cache або Temp зазвичай створюються програмами повторно. "
                "Документи, фото та проєкти TidyAI не пропонує видаляти.",
                "Folders named Cache or Temp are normally recreated by their applications. "
                "TidyAI never proposes deleting documents, photos or projects.",
            )
        )
    if not lines:
        lines.append(
            _text(
                language,
                "Офлайн-помічник відповідає про пам'ять, диски, автозавантаження та кеші. "
                "Для довільних запитань підключіть провайдера ШІ в налаштуваннях.",
                "The offline assistant covers memory, disks, startup entries and caches. "
                "Connect an AI provider in Settings for open questions.",
            )
        )
    return {"answer": "\n".join(lines)}


def rule_explain(payload: Mapping[str, Any]) -> dict[str, str]:
    """Offline answer about a file, straight from the local knowledge base."""
    language = str(payload.get("language", "uk"))
    item = payload.get("item")
    item = item if isinstance(item, dict) else {}
    verdict = str(item.get("rule_verdict", "keep"))
    advice = {
        "safe": _text(language, "Висновок: можна видалити.", "Verdict: safe to delete."),
        "review": _text(
            language,
            "Висновок: вирішуйте після перегляду вмісту.",
            "Verdict: look at it before deciding.",
        ),
        "keep": _text(language, "Висновок: краще не видаляти.", "Verdict: better keep it."),
    }.get(verdict, "")
    note = str(item.get("rule_note", "")).strip()
    return {"answer": f"{note}\n{advice}".strip(), "verdict": verdict}
