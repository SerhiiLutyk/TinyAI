"""Offline notes about well-known programs, and the facts sent to the assistant."""

from __future__ import annotations

import re
from typing import Any, Final

from tidyai.actions.processes import is_protected
from tidyai.safety import RiskLevel

# token in the name -> (rule verdict, Ukrainian note, English note)
_KNOWN: Final[tuple[tuple[tuple[str, ...], RiskLevel, str, str], ...]] = (
    (
        ("securityhealth", "defender", "msmpeng", "antivirus", "avast", "kaspersky", "eset"),
        RiskLevel.KEEP,
        "Захист від вірусів. Не вимикайте.",
        "Virus protection. Leave it running.",
    ),
    (
        ("steam", "epicgames", "battle.net", "ubisoft", "riot"),
        RiskLevel.SAFE,
        "Лаунчер ігор. Можна запускати вручну, коли хочете пограти.",
        "A game launcher. Start it by hand when you want to play.",
    ),
    (
        ("discord", "telegram", "skype", "zoom", "teams", "slack", "viber", "whatsapp"),
        RiskLevel.SAFE,
        "Програма для спілкування. Без автозапуску ви не отримаєте повідомлень, доки не "
        "відкриєте її.",
        "A chat app. Without autostart you get no messages until you open it.",
    ),
    (
        ("spotify", "itunes"),
        RiskLevel.SAFE,
        "Музичний програвач. Автозапуск йому не потрібен.",
        "A music player. It does not need to start with Windows.",
    ),
    (
        ("onedrive", "dropbox", "googledrive", "google drive"),
        RiskLevel.REVIEW,
        "Синхронізація файлів із хмарою. Якщо вимкнути, файли не синхронізуватимуться.",
        "Cloud file sync. Switched off, your files stop syncing.",
    ),
    (
        ("update", "updater"),
        RiskLevel.REVIEW,
        "Служба оновлень програми. Без неї оновлюйте програму вручну.",
        "An application updater. Without it, update the app by hand.",
    ),
    (
        ("nvidia", "radeon", "realtek", "rtkaud", "logi", "razer", "corsair", "synaptics"),
        RiskLevel.REVIEW,
        "Утиліта обладнання (відеокарта, звук, миша). Може керувати важливими функціями.",
        "A hardware utility (graphics, audio, mouse). It may control useful features.",
    ),
    (
        ("chrome", "msedge", "firefox", "opera", "brave", "browser"),
        RiskLevel.SAFE,
        "Веббраузер. Багато вкладок займають багато пам’яті; зайві можна закрити.",
        "A web browser. Many tabs use much memory; close the ones you do not need.",
    ),
)


# Scheduled tasks carry account ids and hex hashes that mean nothing to people.
_NOISE = re.compile(r"[-_ ](S-1-5-21(-\d+)+|[0-9A-Fa-f]{16,}|\d{9,})")


def display_name(name: str) -> str:
    """A readable version of a startup or task name."""
    return _NOISE.sub("", name).strip() or name


def program_note(name: str, language: str) -> tuple[RiskLevel, str]:
    """What the local rules know about a program."""
    lowered = name.lower()
    uk = language == "uk"
    for tokens, risk, note_uk, note_en in _KNOWN:
        if any(token in lowered for token in tokens):
            return risk, note_uk if uk else note_en
    if is_protected(name):
        return RiskLevel.KEEP, (
            "Системний процес Windows. Не закривайте."
            if uk
            else "A Windows system process. Do not close it."
        )
    return RiskLevel.REVIEW, (
        "Локальна база не знає цю програму. Перевірте, чи ви її встановлювали."
        if uk
        else "The local rules do not know this program. Check whether you installed it."
    )


def program_facts(
    name: str,
    *,
    kind: str,
    language: str,
    publisher: str = "",
    impact: str = "",
    ram_mb: int = 0,
    cpu_pct: float = 0.0,
) -> dict[str, Any]:
    """Facts for the assistant: names and numbers, never paths or command lines."""
    risk, note = program_note(name, language)
    facts: dict[str, Any] = {
        "name": name,
        "kind": kind,
        "rule_verdict": risk.value,
        "rule_note": note,
    }
    if publisher:
        facts["publisher"] = publisher
    if impact:
        facts["startup_impact"] = impact
    if ram_mb:
        facts["ram_mb"] = ram_mb
        facts["cpu_percent"] = cpu_pct
    return facts
