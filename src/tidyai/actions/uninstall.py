"""Rules about installed programs and the only way TidyAI starts an uninstaller.

TidyAI removes nothing itself.  After the user confirms, it starts the program's
own uninstaller, without a shell and never silently, so every further step is
visible.  The assistant has no access to this module.
"""

from __future__ import annotations

import ctypes
import os
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path, PureWindowsPath
from typing import Any, Final

from tidyai.core.db import Database
from tidyai.safety import RiskLevel, is_admin
from tidyai.system.apps import InstalledApp, Reader, list_apps, read_registry

SETTINGS_URI: Final = "ms-settings:appsfeatures"
_GUID = re.compile(r"\{[0-9A-Fa-f]{8}(-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}\}")
#: Programs that run whatever text they are given.
_INTERPRETERS: Final = frozenset(
    {
        "cmd",
        "powershell",
        "pwsh",
        "wscript",
        "cscript",
        "mshta",
        "rundll32",
        "regsvr32",
        "reg",
        "regedit",
        "sc",
        "schtasks",
        "net",
        "net1",
        "wmic",
        "forfiles",
        "conhost",
        "explorer",
        "msiexec",
        "bash",
        "wsl",
        "python",
        "pythonw",
    }
)
_SE_ERR_ACCESS_DENIED: Final = 5
_SW_SHOWNORMAL: Final = 1

# (pattern, verdict, Ukrainian note, English note); the first match wins.
_RULES: Final[tuple[tuple[str, RiskLevel, str, str], ...]] = (
    (
        r"\btidyai\b",
        RiskLevel.KEEP,
        "Це сама TidyAI.",
        "This is TidyAI itself.",
    ),
    (
        r"driver ?(booster|pack|updater|easy)|toolbar|web companion|registry (cleaner|fix)"
        r"|pc (accelerator|optimizer|speed)|reimage|webadvisor",
        RiskLevel.SAFE,
        "Панелі, «прискорювачі» та оновлювачі драйверів зазвичай не потрібні.",
        "Toolbars, “boosters” and driver updaters are usually not needed.",
    ),
    (
        r"visual c\+\+|redistributable|\.net\b|webview2|directx|windows desktop runtime"
        r"|software development kit|\bvulkan\b",
        RiskLevel.KEEP,
        "Спільна бібліотека: без неї можуть не запускатися інші програми та ігри.",
        "A shared library: other programs and games may stop working without it.",
    ),
    (
        r"\bdrivers?\b|драйвер|chipset|physx|\brealtek\b|amd software|nvidia (graphics|hd audio"
        r"|framework)|intel.*(graphics (driver|software|command)|management engine"
        r"|rapid storage|serial io)",
        RiskLevel.KEEP,
        "Драйвер або його складова: від нього залежить обладнання.",
        "A driver or a part of one: hardware depends on it.",
    ),
    (
        r"microsoft edge|windows (update|security)|microsoft update health",
        RiskLevel.KEEP,
        "Частина Windows.",
        "A part of Windows.",
    ),
    (
        r"antivirus|kaspersky|\beset\b|avast|bitdefender|malwarebytes|\bnorton\b|mcafee",
        RiskLevel.REVIEW,
        "Захисна програма. Після видалення перевірте, що захист Windows увімкнений.",
        "A security program. After removing it, check that Windows protection is on.",
    ),
)
_UNKNOWN: Final = (
    "Локальні правила не знають цю програму. Видаляйте, якщо не користуєтеся нею.",
    "The local rules do not know this program. Remove it if you do not use it.",
)


def app_note(app: InstalledApp, language: str) -> tuple[RiskLevel, str]:
    """What the local rules say about removing a program."""
    name = app.name.lower()
    uk = language == "uk"
    for pattern, risk, note_uk, note_en in _RULES:
        if re.search(pattern, name):
            return risk, note_uk if uk else note_en
    return RiskLevel.REVIEW, _UNKNOWN[0 if uk else 1]


def app_facts(app: InstalledApp, language: str, today: date | None = None) -> dict[str, Any]:
    """What the assistant is told: no paths and no commands."""
    risk, note = app_note(app, language)
    facts: dict[str, Any] = {
        "name": app.name,
        "kind": "installed program",
        "rule_verdict": risk.value,
        "rule_note": note,
    }
    if app.publisher:
        facts["publisher"] = app.publisher
    if app.version:
        facts["version"] = app.version
    if app.size_bytes:
        facts["size_mb"] = round(app.size_bytes / 1024**2, 1)
    if app.installed:
        facts["installed_days_ago"] = max(0, ((today or date.today()) - app.installed).days)
    return facts


@dataclass(frozen=True)
class Command:
    program: str
    parameters: str = ""


@dataclass(frozen=True)
class Check:
    command: Command | None = None
    #: Why not: ``rule_keep``, ``no_command``, ``interpreter``, ``not_found``
    #: or ``elevated_user``.
    reason: str = ""

    @property
    def allowed(self) -> bool:
        return self.command is not None


def _system_msiexec() -> str:
    root = os.environ.get("SYSTEMROOT", r"C:\Windows")
    return str(PureWindowsPath(root) / "System32" / "msiexec.exe")


def split_command(text: str, exists: Callable[[str], bool]) -> Command | None:
    """``program`` and parameters of an uninstall string, if the program exists."""
    text = os.path.expandvars(text.strip())
    if text.startswith('"'):
        program, quote, rest = text[1:].partition('"')
        return Command(program, rest.strip()) if quote and exists(program) else None
    for match in re.finditer(r"\.exe(?=\s|$)", text, re.IGNORECASE):
        program = text[: match.end()]
        if exists(program):
            return Command(program, text[match.end() :].strip())
    return None


def check_uninstall(
    app: InstalledApp,
    *,
    elevated: bool,
    exists: Callable[[str], bool] = os.path.isfile,
    home: str | None = None,
) -> Check:
    """May TidyAI start this uninstaller?  Deterministic and final."""
    if app_note(app, "en")[0] is RiskLevel.KEEP:
        return Check(reason="rule_keep")
    # A user-writable entry must not choose what runs with administrator rights.
    if elevated and app.per_user:
        return Check(reason="elevated_user")
    text = app.uninstall_command
    guid = _GUID.search(app.key) if app.windows_installer else None
    if guid is None and re.match(r'^"?([^"]*\\)?msiexec(\.exe)?"?\s', text, re.IGNORECASE):
        guid = _GUID.search(text)
        if guid is None:
            return Check(reason="interpreter")
    if guid is not None:
        # Rebuilt from the product code alone: no other switches are passed on.
        return Check(Command(_system_msiexec(), f"/X{guid.group(0)}"))
    if not text:
        return Check(reason="no_command")
    command = split_command(text, exists)
    if command is None:
        first = re.split(r"[\\/]", text.strip('"').split(" ")[0])[-1].lower()
        reason = "interpreter" if first.removesuffix(".exe") in _INTERPRETERS else "not_found"
        return Check(reason=reason)
    path = PureWindowsPath(command.program)
    if path.suffix.lower() != ".exe" or path.stem.lower() in _INTERPRETERS:
        return Check(reason="interpreter")
    if not path.is_absolute() or command.program.startswith("\\\\"):
        return Check(reason="not_found")
    profile = PureWindowsPath(home or str(Path.home()))
    if elevated and path.is_relative_to(profile):
        return Check(reason="elevated_user")
    return Check(command)


def _shell_launch(command: Command) -> int:  # pragma: no cover - starts a real program
    if sys.platform != "win32":
        return 0
    # ShellExecute lets the uninstaller show its own UAC prompt.
    return int(
        ctypes.windll.shell32.ShellExecuteW(
            None,
            "open",
            command.program,
            command.parameters,
            str(PureWindowsPath(command.program).parent),
            _SW_SHOWNORMAL,
        )
    )


def _open_uri(uri: str) -> None:  # pragma: no cover - opens Windows settings
    os.startfile(uri)


class AppsService:
    def __init__(
        self,
        db: Database,
        *,
        reader: Reader = read_registry,
        launcher: Callable[[Command], int] = _shell_launch,
        opener: Callable[[str], None] = _open_uri,
        admin_checker: Callable[[], bool] = is_admin,
        exists: Callable[[str], bool] = os.path.isfile,
    ) -> None:
        self.db = db
        self._reader = reader
        self._launcher = launcher
        self._opener = opener
        self._admin = admin_checker
        self._exists = exists

    def apps(self) -> list[InstalledApp]:
        return list_apps(self._reader)

    def check(self, app: InstalledApp) -> Check:
        return check_uninstall(app, elevated=self._admin(), exists=self._exists)

    def uninstall(self, app: InstalledApp) -> str:
        """Start the uninstaller.  ``started``, ``cancelled``, ``failed`` or a reason."""
        check = self.check(app)
        if check.command is None:
            self.db.add_audit("programs", "uninstall", app.name, "blocked", detail=check.reason)
            return check.reason
        try:
            code = self._launcher(check.command)
        except OSError as exc:
            self.db.add_audit("programs", "uninstall", app.name, "failed", detail=str(exc)[:300])
            return "failed"
        if code > 32:
            status = "started"
        else:
            status = "cancelled" if code == _SE_ERR_ACCESS_DENIED else "failed"
        self.db.add_audit(
            "programs", "uninstall", app.name, status, detail=check.command.program[:300]
        )
        return status

    def open_windows_settings(self) -> bool:
        try:
            self._opener(SETTINGS_URI)
        except OSError:
            return False
        return True
