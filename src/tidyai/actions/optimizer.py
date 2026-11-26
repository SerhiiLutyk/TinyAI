"""Optimizer service: gather facts, get a plan, validate, apply and undo."""

from __future__ import annotations

import os
from collections.abc import Callable, Collection, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from loguru import logger

from tidyai.actions.context import system_summary
from tidyai.actions.startup import StartupController, StartupError, is_protected
from tidyai.actions.tweaks import TWEAK_IDS, TWEAKS, TweakController, find_tweak
from tidyai.ai.advisor import AiAdvisor
from tidyai.ai.plan import (
    OptimizeMode,
    Plan,
    PlanContext,
    ProcessFact,
    StartupFact,
    TweakFact,
)
from tidyai.core import paths
from tidyai.core.db import Database
from tidyai.safety import (
    ALLOWED_POWER_PLANS,
    ActionRequest,
    ActionType,
    RestorePointResult,
    UndoKind,
    UndoRecord,
    UndoRegistry,
    UndoResult,
    create_restore_point,
    validate_action,
)
from tidyai.system import power
from tidyai.system.models import SystemSnapshot
from tidyai.system.processes import ProcessInfo, top_processes
from tidyai.system.startup import StartupEntry, collect_startup_entries

CLEAN_CATEGORY_IDS: tuple[str, ...] = ("temp", "browser", "app", "thumbnails", "crash", "wer")
ALL_PARTS: tuple[str, ...] = ("startup", "power", "processes")
EXECUTABLE_TYPES = frozenset(
    {ActionType.DISABLE_STARTUP_ENTRY, ActionType.SET_POWER_PLAN, ActionType.APPLY_TWEAK}
)


class PowerBackend(Protocol):
    def list_plans(self) -> list[power.PowerPlan]: ...
    def activate(self, guid: str) -> tuple[bool, str]: ...


class WindowsPower:
    def list_plans(self) -> list[power.PowerPlan]:
        return power.list_power_plans()

    def activate(self, guid: str) -> tuple[bool, str]:
        if guid.lower() in ALLOWED_POWER_PLANS:
            return power.set_active_plan(guid)
        # Undo may need to bring back a vendor plan that existed before.
        if guid.lower() not in {plan.guid for plan in self.list_plans()}:
            return False, "Power plan does not exist on this PC."
        done = power._default_runner(["powercfg", "/setactive", guid.lower()])
        ok = done is not None and done.returncode == 0
        return ok, "ok" if ok else "powercfg failed"


@dataclass(frozen=True)
class OptimizerState:
    context: PlanContext
    entries: tuple[StartupEntry, ...] = ()
    plans: tuple[power.PowerPlan, ...] = ()
    processes: tuple[ProcessInfo, ...] = ()
    tweaks: Mapping[str, bool] = field(default_factory=dict)

    @property
    def active_plan(self) -> power.PowerPlan | None:
        return next((plan for plan in self.plans if plan.is_active), None)

    def entry(self, entry_id: str) -> StartupEntry | None:
        return next((entry for entry in self.entries if entry.id == entry_id), None)


@dataclass(frozen=True)
class Recommendation:
    key: str
    action: ActionRequest
    allowed: bool
    blocked_reason: str = ""
    subject: str = ""
    detail: str = ""

    @property
    def executable(self) -> bool:
        return self.allowed and self.action.type in EXECUTABLE_TYPES


@dataclass(frozen=True)
class Recommendations:
    items: tuple[Recommendation, ...] = ()
    summary: str = ""
    used_ai: bool = False
    provider: str = "rules"
    error: str = ""
    dropped: int = 0


@dataclass(frozen=True)
class ApplyReport:
    applied: tuple[str, ...] = ()
    failed: tuple[tuple[str, str], ...] = ()
    restore_point: RestorePointResult | None = None
    action_ids: tuple[int, ...] = field(default=())


def _default_controller() -> StartupController:
    appdata = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    startup = appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    return StartupController(startup, paths.data_dir() / "disabled_startup")


class OptimizerService:
    def __init__(
        self,
        db: Database,
        *,
        startup_loader: Callable[..., list[StartupEntry]] = collect_startup_entries,
        process_loader: Callable[[], list[ProcessInfo]] = top_processes,
        controller: StartupController | None = None,
        power_backend: PowerBackend | None = None,
        require_restore_point: bool = True,
        restore_point_factory: Callable[[], RestorePointResult] | None = None,
        tweaks: TweakController | None = None,
    ) -> None:
        self.db = db
        self._load_startup = startup_loader
        self._load_processes = process_loader
        self.controller = controller or _default_controller()
        self.tweaks = tweaks or TweakController()
        self.power: PowerBackend = power_backend or WindowsPower()
        self.require_restore_point = require_restore_point
        self._restore_factory = restore_point_factory or (
            lambda: create_restore_point("TidyAI before optimization")
        )
        self._restore: RestorePointResult | None = None
        self.undo_registry = UndoRegistry()
        self.undo_registry.register(UndoKind.STARTUP_ENTRY, self.controller.restore)
        self.undo_registry.register(UndoKind.POWER_PLAN, self._restore_power)
        self.undo_registry.register(UndoKind.TWEAK, self.tweaks.restore)

    # -- facts ----------------------------------------------------------
    def gather(
        self,
        mode: OptimizeMode = "balanced",
        snapshot: SystemSnapshot | None = None,
        *,
        goal: str = "",
        previous: OptimizerState | None = None,
        reload: Collection[str] = ALL_PARTS,
    ) -> OptimizerState:
        """Read the system.  With ``previous``, only the parts in ``reload``.

        The slow reads (startup tasks, processes) run side by side.
        """
        wanted = set(ALL_PARTS if previous is None else reload)
        with ThreadPoolExecutor(max_workers=3) as pool:
            startup_job = pool.submit(self._load_startup) if "startup" in wanted else None
            power_job = pool.submit(self.power.list_plans) if "power" in wanted else None
            process_job = pool.submit(self._load_processes) if "processes" in wanted else None
        old = previous or OptimizerState(PlanContext())
        entries = old.entries if startup_job is None else tuple(startup_job.result())
        plans = old.plans if power_job is None else tuple(power_job.result())
        processes = old.processes
        if process_job is not None:
            try:
                processes = tuple(process_job.result())
            except Exception as exc:  # pragma: no cover - driver oddities
                logger.debug("Process sampling failed: {}", exc)
                processes = ()
        active = next((plan.guid for plan in plans if plan.is_active), "")
        tweaks = self.tweaks.states()
        context = PlanContext(
            mode=mode,
            system={} if snapshot is None else system_summary(snapshot),
            startup=tuple(
                StartupFact(
                    id=entry.id,
                    name=entry.name,
                    publisher=entry.publisher,
                    impact=entry.impact,
                    scope=entry.scope,
                )
                for entry in entries
                if entry.enabled
            ),
            processes=tuple(
                ProcessFact(name=item.name, ram_mb=item.ram_mb, cpu_pct=item.cpu_pct)
                for item in processes
            ),
            power_plan=active,
            power_plans=tuple(plan.guid for plan in plans if plan.guid in ALLOWED_POWER_PLANS),
            categories=CLEAN_CATEGORY_IDS,
            tweaks=tuple(
                TweakFact(id=tweak.id, enabled=tweaks[tweak.id], modes=tweak.modes)
                for tweak in TWEAKS
                if tweak.id in tweaks
            ),
            goal=goal,
        )
        return OptimizerState(context, entries, plans, processes, tweaks)

    # -- planning -------------------------------------------------------
    def recommend(
        self, state: OptimizerState, advisor: AiAdvisor, *, language: str = "uk"
    ) -> Recommendations:
        plan: Plan = advisor.plan(state.context, language=language)
        items: list[Recommendation] = []
        seen: set[str] = set()
        for action in plan.actions:
            item = self._describe(action, state)
            if item.key in seen:
                continue
            seen.add(item.key)
            items.append(item)
            if not item.allowed:
                self.db.add_audit(
                    "optimize",
                    action.type.value,
                    action.target_id or "-",
                    "blocked",
                    detail=item.blocked_reason,
                    actor="validator",
                )
        return Recommendations(
            items=tuple(items),
            summary=plan.summary,
            used_ai=plan.used_ai,
            provider=plan.provider,
            error=plan.error,
            dropped=plan.dropped,
        )

    def _describe(self, action: ActionRequest, state: OptimizerState) -> Recommendation:
        verdict = validate_action(
            action,
            startup_scopes={entry.id: entry.scope for entry in state.entries},
            category_ids=state.context.categories,
            tweak_ids=TWEAK_IDS,
        )
        allowed, reason = verdict.allowed, "" if verdict.allowed else verdict.reason
        subject, detail = action.target_id, ""
        params = verdict.sanitized_params or {}
        key = f"{action.type.value}:{action.target_id}"
        if action.type is ActionType.DISABLE_STARTUP_ENTRY:
            entry = state.entry(action.target_id)
            if entry is not None:
                subject, detail = entry.name, entry.command
                if allowed and is_protected(entry):
                    allowed, reason = False, "protected_entry"
        elif action.type is ActionType.SET_POWER_PLAN:
            guid = str(params.get("guid") or action.params.get("guid", "")).lower()
            subject = power.plan_key(guid) or guid
            key = f"{action.type.value}:{guid}"
            if allowed and guid not in {plan.guid for plan in state.plans}:
                allowed, reason = False, "power_plan_missing"
        elif action.type is ActionType.APPLY_TWEAK:
            if allowed and state.tweaks.get(action.target_id) is not False:
                allowed, reason = False, "already_applied"
        elif action.type is ActionType.SUGGEST_MANUAL:
            subject = str(params.get("text", action.reason))
            key = f"{action.type.value}:{subject}"
        return Recommendation(key, action, allowed, reason, subject, detail)

    # -- execution ------------------------------------------------------
    def apply(self, state: OptimizerState, selected: Sequence[Recommendation]) -> ApplyReport:
        """Apply user-confirmed recommendations.  Each one is validated again."""
        wanted = [item for item in selected if item.executable]
        if not wanted:
            return ApplyReport()
        restore = self._restore_point_once() if self.require_restore_point else None
        applied: list[str] = []
        failed: list[tuple[str, str]] = []
        ids: list[int] = []
        for item in wanted:
            fresh = self._describe(item.action, state)
            kind = item.action.type.value
            if not fresh.executable:
                failed.append((item.subject, fresh.blocked_reason))
                self.db.add_audit(
                    "optimize", kind, item.subject, "blocked", detail=fresh.blocked_reason
                )
                continue
            try:
                record = self._execute(fresh, state)
            except (StartupError, OSError) as exc:
                failed.append((item.subject, str(exc)))
                self.db.add_audit("optimize", kind, item.subject, "failed", detail=str(exc)[:300])
                continue
            ids.append(
                self.db.add_action(
                    kind,
                    item.action.target_id
                    if item.action.type is ActionType.APPLY_TWEAK
                    else item.subject,
                    payload={"reason": item.action.reason},
                    undo=record.model_dump(mode="json"),
                    undoable=record.reversible,
                )
            )
            applied.append(item.subject)
            self.db.add_audit("optimize", kind, item.subject, "ok", detail=record.description)
        return ApplyReport(tuple(applied), tuple(failed), restore, tuple(ids))

    def _execute(self, item: Recommendation, state: OptimizerState) -> UndoRecord:
        if item.action.type is ActionType.APPLY_TWEAK:
            tweak = find_tweak(item.action.target_id)
            if tweak is None:  # pragma: no cover - validated just above
                raise StartupError("unknown setting")
            return self.tweaks.set(tweak, True)
        if item.action.type is ActionType.DISABLE_STARTUP_ENTRY:
            entry = state.entry(item.action.target_id)
            if entry is None:  # pragma: no cover - validated just above
                raise StartupError("unknown startup entry")
            return self.controller.disable(entry)
        guid = str(item.action.params.get("guid", "")).strip().lower()
        previous = next((plan.guid for plan in self.power.list_plans() if plan.is_active), "")
        if not previous:
            raise StartupError("the current power plan is unknown, so it could not be restored")
        ok, message = self.power.activate(guid)
        if not ok:
            raise StartupError(message)
        return UndoRecord(
            kind=UndoKind.POWER_PLAN,
            target=item.subject or guid,
            data={"previous": previous, "applied": guid},
            description=f"Power plan changed to {item.subject or guid}",
        )

    # -- direct switches (the user flips them, no model involved) -----------
    def set_tweak(self, tweak_id: str, enabled: bool) -> UndoResult:
        """Turn one catalogue setting on or off."""
        tweak = find_tweak(tweak_id)
        if tweak is None:
            return UndoResult.failure("unknown setting")
        kind = ActionType.APPLY_TWEAK.value
        if not enabled:
            # Going back to exactly what was there beats writing a default.
            earlier = self.applied_action(kind, tweak_id)
            if earlier is not None:
                result = self.undo(earlier)
                if not result.ok or not self.tweaks.is_on(tweak):
                    return result
        try:
            if self.require_restore_point:
                self._restore_point_once()
            record = self.tweaks.set(tweak, enabled)
        except (StartupError, OSError) as exc:
            self.db.add_audit("optimize", kind, tweak_id, "failed", detail=str(exc)[:300])
            return UndoResult.failure(str(exc))
        self.db.add_action(
            kind,
            tweak_id,
            payload={"enabled": enabled},
            undo=record.model_dump(mode="json"),
        )
        self.db.add_audit("optimize", kind, tweak_id, "ok", detail=f"enabled={enabled}")
        return UndoResult.success()

    def disable_startup(self, state: OptimizerState, entry_id: str) -> ApplyReport:
        """Switch one startup entry off, with the same checks as any action."""
        action = ActionRequest(type=ActionType.DISABLE_STARTUP_ENTRY, target_id=entry_id)
        return self.apply(state, [self._describe(action, state)])

    def disabled_startup(self) -> list[tuple[int, str]]:
        """``(action id, name)`` of entries switched off here and still off."""
        kind = ActionType.DISABLE_STARTUP_ENTRY.value
        return [
            (row.id, row.target)
            for row in self.db.list_actions(limit=1000)
            if row.kind == kind and row.status == "applied" and row.undoable
        ]

    def applied_action(self, kind: str, target: str) -> int | None:
        """The newest still-applied change of this kind that enabled something."""
        for row in self.db.list_actions(limit=1000):
            if row.kind == kind and row.target == target and row.status == "applied":
                return row.id if row.payload.get("enabled", True) else None
        return None

    def undo(self, action_id: int) -> UndoResult:
        action = next(
            (row for row in self.db.list_actions(limit=1000) if row.id == action_id), None
        )
        if action is None or not action.undoable or action.status != "applied":
            return UndoResult.failure("This change cannot be undone.")
        try:
            record = UndoRecord.model_validate(action.undo)
        except ValueError:
            return UndoResult.failure("The undo record is damaged.")
        result = self.undo_registry.revert(record)
        if result.ok:
            self.db.mark_action_undone(action_id)
        self.db.add_audit(
            "undo",
            action.kind,
            action.target,
            "ok" if result.ok else "failed",
            detail=result.message[:300],
        )
        return result

    def _restore_power(self, record: UndoRecord) -> UndoResult:
        ok, message = self.power.activate(str(record.data.get("previous", "")))
        return UndoResult.success() if ok else UndoResult.failure(message)

    def _restore_point_once(self) -> RestorePointResult:
        if self._restore is None:
            try:
                self._restore = self._restore_factory()
            except Exception as exc:  # pragma: no cover - factory is defensive
                self._restore = RestorePointResult(
                    created=False, reason="runner_failed", details=str(exc)[:300]
                )
        return self._restore
