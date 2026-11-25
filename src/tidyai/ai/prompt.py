"""Prompt construction and privacy scrubbing.

Only sanitised metadata leaves the machine: a candidate id, a short label, an
optional folder, sizes and the rule-engine risk.  Full paths, user names,
command lines and file contents are never sent.  The scrubber is applied here,
in one place, so every provider gets the same guarantees.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from tidyai.ai.models import Candidate
from tidyai.core.config import PrivacyConfig

_PLACEHOLDER_USER = "<user>"
_WHITESPACE = re.compile(r"\s+")
# Keep ordinary name and question punctuation; everything else (control
# characters, exotic symbols) is replaced with a space before the text leaves
# the machine.  The result is embedded as a JSON string, so quotes are safe.
_SAFE_LABEL = re.compile(r"[^\w .()\[\]{}\-?!,;:'\"%<>—–«»’]+", re.UNICODE)

PROMPTS_DIR = Path(__file__).parent / "prompts"


def load_template(name: str) -> str:
    """Read a versioned prompt template shipped with the package."""
    return (PROMPTS_DIR / f"{name}.md").read_text(encoding="utf-8")


SYSTEM_PROMPT = load_template("review_v1")

_TASK_HINTS: dict[str, str] = {
    "junk": "Review these cleanup candidates. Prefer keeping anything that looks personal.",
    "startup": "Review these startup entries. Disabling an entry must never be destructive.",
    "system": "Review these system observations and suggest safe, reversible advice.",
    "general": (
        "Answer the user's question about PC maintenance using only safe, reversible advice."
    ),
}


@dataclass(frozen=True)
class Prompt:
    """A provider-ready prompt plus the candidates it refers to."""

    system: str
    user: str
    candidates: tuple[Candidate, ...]


def current_username() -> str:
    name = os.environ.get("USERNAME") or os.environ.get("USER") or ""
    if name:
        return name
    try:
        return Path.home().name
    except RuntimeError:  # pragma: no cover - pathological environments
        return ""


def scrub_text(text: str, username: str = "", *, limit: int = 160) -> str:
    """Remove user-identifying fragments and control characters."""
    cleaned = _WHITESPACE.sub(" ", text).strip()
    if username:
        cleaned = re.sub(re.escape(username), _PLACEHOLDER_USER, cleaned, flags=re.IGNORECASE)
    cleaned = cleaned.replace(str(Path.home()), "%USERPROFILE%")
    cleaned = _SAFE_LABEL.sub(" ", cleaned)
    return _WHITESPACE.sub(" ", cleaned).strip()[:limit]


def _folder_hint(folder: str, *, level_only: bool) -> str:
    if not folder:
        return ""
    parts = [part for part in re.split(r"[\\/]+", folder) if part]
    if not parts:
        return ""
    if level_only:
        return parts[-1][:160]
    return "\\".join(parts[-3:])[:160]


def sanitise_candidates(
    candidates: Sequence[Candidate],
    privacy: PrivacyConfig,
    *,
    username: str | None = None,
) -> tuple[Candidate, ...]:
    """Apply per-kind toggles, the candidate cap and text scrubbing."""
    name = current_username() if username is None else username
    sanitised: list[Candidate] = []
    for candidate in candidates:
        if candidate.kind == "startup" and not privacy.send_startup_entries:
            continue
        if candidate.kind == "process" and not privacy.send_processes:
            continue
        label = scrub_text(candidate.label, name, limit=120) or "item"
        folder = _folder_hint(candidate.folder, level_only=privacy.folder_level_only)
        if privacy.anonymize_user:
            folder = scrub_text(folder, name, limit=120)
        sanitised.append(
            candidate.model_copy(
                update={
                    "label": label,
                    "folder": folder,
                }
            )
        )
        if len(sanitised) >= privacy.max_candidates:
            break
    return tuple(sanitised)


def build_payload(
    candidates: Sequence[Candidate],
    *,
    language: str = "uk",
    task: str = "junk",
    extra_question: str = "",
    username: str | None = None,
) -> dict[str, object]:
    """Build the user-data mapping that is sent to the model.

    Kept separate from :func:`build_prompt` so the "preview payload" dialog can
    render exactly the same structure the provider will receive.
    """
    name = current_username() if username is None else username
    payload: dict[str, object] = {
        "language": language,
        "task": task,
        "instruction": _TASK_HINTS.get(task, _TASK_HINTS["general"]),
        "candidates": [
            {
                "id": candidate.id,
                "kind": candidate.kind,
                "label": scrub_text(candidate.label, name, limit=120),
                "folder": scrub_text(candidate.folder, name, limit=120),
                "size_mb": round(candidate.size_bytes / (1024 * 1024), 1),
                "files": candidate.file_count,
                "rule_risk": candidate.rule_risk.value,
            }
            for candidate in candidates
        ],
    }
    if extra_question:
        payload["question"] = scrub_text(extra_question, name, limit=300)
    return payload


def build_prompt(
    candidates: tuple[Candidate, ...],
    *,
    language: str = "uk",
    task: str = "junk",
    extra_question: str = "",
    username: str | None = None,
) -> Prompt:
    """Render the system/user pair for a provider."""
    payload = build_payload(
        candidates,
        language=language,
        task=task,
        extra_question=extra_question,
        username=username,
    )
    user = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return Prompt(system=SYSTEM_PROMPT, user=user, candidates=candidates)
