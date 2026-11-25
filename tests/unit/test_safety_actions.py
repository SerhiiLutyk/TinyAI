"""Action validation and conservative verdict merging."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from tidyai.safety import (
    ALLOWED_POWER_PLANS,
    ActionRequest,
    ActionType,
    ActionVerdict,
    PathVerdict,
    RejectReason,
    RiskLevel,
    is_selectable,
    merge_verdict,
    merge_verdict_map,
    most_conservative,
    normalise_path_text,
    parse_risk,
    summarize_risks,
    validate_action,
    validate_actions,
    validate_power_plan_guid,
)
from tidyai.safety.verdicts import needs_attention


@pytest.mark.parametrize("guid", sorted(ALLOWED_POWER_PLANS))
def test_known_power_plans_are_allowed(guid: str) -> None:
    assert validate_power_plan_guid(guid.upper()) is True
    assert validate_power_plan_guid(f"  {guid}  ") is True


@pytest.mark.parametrize(
    "guid",
    [
        "",
        "not-a-guid",
        "00000000-0000-0000-0000-000000000000",
        "381b4222-f646-4c94-8f1b-2f1b8e1f5b6",
    ],
)
def test_unknown_power_plans_are_rejected(guid: str) -> None:
    assert validate_power_plan_guid(guid) is False


def test_disable_startup_entry_requires_a_target() -> None:
    request = ActionRequest(type=ActionType.DISABLE_STARTUP_ENTRY)
    assert validate_action(request).reason == "missing_target"


def test_disable_startup_entry_rejects_unknown_entry() -> None:
    request = ActionRequest(type=ActionType.DISABLE_STARTUP_ENTRY, target_id="steam")
    verdict = validate_action(request, startup_scopes={"other": "user"})
    assert verdict.reason == "unknown_startup_entry"


@pytest.mark.parametrize("scope", ["machine", "system", "HKLM", ""])
def test_disable_startup_entry_is_user_scope_only(scope: str) -> None:
    request = ActionRequest(type=ActionType.DISABLE_STARTUP_ENTRY, target_id="steam")
    verdict = validate_action(request, startup_scopes={"steam": scope})
    assert verdict.allowed is False
    assert verdict.reason == "machine_scope_forbidden"


def test_disable_startup_entry_user_scope_is_allowed() -> None:
    request = ActionRequest(
        type=ActionType.DISABLE_STARTUP_ENTRY, target_id="steam", reason="startup impact high"
    )
    verdict = validate_action(request, startup_scopes={"steam": "user"})
    assert verdict.allowed is True
    assert verdict.action is request
    assert verdict.sanitized_params == {}


def test_set_power_plan_requires_a_whitelisted_guid() -> None:
    request = ActionRequest(type=ActionType.SET_POWER_PLAN, params={"guid": "evil"})
    assert validate_action(request).reason == "power_plan_not_allowed"


def test_set_power_plan_sanitises_the_guid() -> None:
    guid = "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c"
    request = ActionRequest(type=ActionType.SET_POWER_PLAN, params={"guid": f" {guid.upper()} "})
    verdict = validate_action(request)
    assert verdict.allowed is True
    assert verdict.sanitized_params == {"guid": guid}


def test_clear_category_must_exist() -> None:
    request = ActionRequest(type=ActionType.CLEAR_CATEGORY, target_id="ghost")
    assert validate_action(request, category_ids=["temp"]).reason == "unknown_category"


def test_clear_category_is_allowed() -> None:
    request = ActionRequest(type=ActionType.CLEAR_CATEGORY, target_id="temp")
    verdict = validate_action(request, category_ids=["temp", "logs"])
    assert verdict.allowed is True


def test_suggest_manual_uses_reason_when_text_is_missing() -> None:
    request = ActionRequest(type=ActionType.SUGGEST_MANUAL, reason="Empty the Downloads folder")
    verdict = validate_action(request)
    assert verdict.allowed is True
    assert verdict.sanitized_params == {"text": "Empty the Downloads folder"}


def test_suggest_manual_strips_control_characters_and_limits_length() -> None:
    text = "x" * 400 + "\x00"
    request = ActionRequest(type=ActionType.SUGGEST_MANUAL, params={"text": text})
    verdict = validate_action(request)
    assert verdict.allowed is True
    sanitized = (verdict.sanitized_params or {})["text"]
    assert len(sanitized) == 300
    assert "\x00" not in sanitized


def test_suggest_manual_rejects_empty_text() -> None:
    request = ActionRequest(type=ActionType.SUGGEST_MANUAL, params={"text": "\x00\x00"})
    assert validate_action(request).reason == "empty_suggestion"


@pytest.mark.parametrize(
    "action",
    [
        ActionRequest(type=ActionType.DISABLE_STARTUP_ENTRY, target_id="x", params={"force": True}),
        ActionRequest(type=ActionType.SET_POWER_PLAN, params={"guid": "x", "extra": 1}),
        ActionRequest(type=ActionType.CLEAR_CATEGORY, target_id="temp", params={"path": "C:\\"}),
        ActionRequest(type=ActionType.SUGGEST_MANUAL, params={"text": "hello", "cmd": "del"}),
    ],
)
def test_unexpected_parameters_are_rejected(action: ActionRequest) -> None:
    verdict = validate_action(action, category_ids=["temp"])
    assert verdict.allowed is False
    assert verdict.reason.startswith("unexpected_params:")


def test_unexpected_parameters_are_reported_sorted() -> None:
    request = ActionRequest(type=ActionType.SET_POWER_PLAN, params={"guid": "x", "z": 1, "a": 2})
    assert validate_action(request).reason == "unexpected_params:a,z"


def test_validate_actions_returns_one_verdict_per_request() -> None:
    requests = [
        ActionRequest(type=ActionType.CLEAR_CATEGORY, target_id="temp"),
        ActionRequest(type=ActionType.CLEAR_CATEGORY, target_id="missing"),
    ]
    verdicts = validate_actions(requests, category_ids=["temp"])
    assert [verdict.allowed for verdict in verdicts] == [True, False]


def test_action_request_defaults() -> None:
    request = ActionRequest(type=ActionType.SUGGEST_MANUAL)
    assert request.target_id == ""
    assert request.params == {}
    assert request.reason == ""


def test_action_request_normalises_none_params() -> None:
    request = ActionRequest(type=ActionType.SUGGEST_MANUAL, params=None)  # type: ignore[arg-type]
    assert request.params == {}


def test_action_request_rejects_non_mapping_params() -> None:
    with pytest.raises(ValidationError):
        ActionRequest(type=ActionType.SUGGEST_MANUAL, params=["text"])  # type: ignore[arg-type]


def test_action_request_rejects_extra_fields() -> None:
    with pytest.raises(ValidationError):
        ActionRequest(type=ActionType.SUGGEST_MANUAL, shell=True)  # type: ignore[call-arg]


def test_action_request_strips_control_characters() -> None:
    request = ActionRequest(
        type=ActionType.SUGGEST_MANUAL, target_id="a\x00b", reason="line\x07one\nline two"
    )
    assert request.target_id == "ab"
    assert request.reason == "lineone\nline two"


def test_action_request_enforces_target_length() -> None:
    with pytest.raises(ValidationError):
        ActionRequest(type=ActionType.CLEAR_CATEGORY, target_id="x" * 201)


def test_path_verdict_helpers(tmp_path: Path) -> None:
    allowed = PathVerdict.allow(tmp_path)
    assert allowed.allowed is True
    assert allowed.reason == "allowed"
    assert allowed.resolved == tmp_path
    denied = PathVerdict.deny(RejectReason.DRIVE_ROOT, "detail")
    assert denied.allowed is False
    assert denied.reason == str(RejectReason.DRIVE_ROOT)
    assert denied.detail == "detail"


def test_action_verdict_is_a_plain_record() -> None:
    verdict = ActionVerdict(True, "allowed")
    assert verdict.allowed is True
    assert verdict.action is None


def test_normalise_path_text(tmp_path: Path) -> None:
    assert normalise_path_text(str(tmp_path).upper()) == normalise_path_text(tmp_path)


# ---------------------------------------------------------------------------
# Risk levels and merging


def test_risk_level_values() -> None:
    assert RiskLevel.SAFE.value == "safe"
    assert RiskLevel.REVIEW.value == "review"
    assert RiskLevel.KEEP.value == "keep"


def test_parse_risk() -> None:
    assert parse_risk(None) is None
    assert parse_risk(RiskLevel.KEEP) is RiskLevel.KEEP
    assert parse_risk(" SAFE ") is RiskLevel.SAFE
    assert parse_risk("unknown") is None


def test_most_conservative() -> None:
    assert most_conservative(RiskLevel.SAFE, RiskLevel.REVIEW) is RiskLevel.REVIEW
    assert most_conservative(RiskLevel.KEEP, None, RiskLevel.SAFE) is RiskLevel.KEEP
    assert most_conservative() is RiskLevel.REVIEW


def test_merge_verdict_never_lowers_risk() -> None:
    assert merge_verdict(RiskLevel.KEEP, RiskLevel.SAFE) is RiskLevel.KEEP
    assert merge_verdict(RiskLevel.SAFE, RiskLevel.KEEP) is RiskLevel.KEEP
    assert merge_verdict(RiskLevel.REVIEW, None) is RiskLevel.REVIEW


def test_merge_verdict_treats_invalid_rule_as_review() -> None:
    assert merge_verdict("nonsense", None) is RiskLevel.REVIEW
    assert merge_verdict("nonsense", RiskLevel.SAFE) is RiskLevel.REVIEW


def test_merge_verdict_ignores_invalid_ai_value() -> None:
    assert merge_verdict(RiskLevel.SAFE, "nonsense") is RiskLevel.SAFE


def test_merge_verdict_map() -> None:
    merged = merge_verdict_map(
        {"a": RiskLevel.SAFE, "b": RiskLevel.REVIEW},
        {"a": RiskLevel.REVIEW, "b": "keep", "ignored": RiskLevel.KEEP},
    )
    assert merged == {"a": RiskLevel.REVIEW, "b": RiskLevel.KEEP}


def test_is_selectable() -> None:
    assert is_selectable(RiskLevel.SAFE) is True
    assert is_selectable("safe") is True
    assert is_selectable(RiskLevel.REVIEW) is False
    assert is_selectable("garbage") is False


def test_needs_attention() -> None:
    assert needs_attention([RiskLevel.SAFE]) is False
    assert needs_attention([RiskLevel.SAFE, RiskLevel.KEEP]) is True
    assert needs_attention(["garbage"]) is True
    assert needs_attention([]) is False


def test_summarize_risks() -> None:
    assert summarize_risks(
        [RiskLevel.SAFE, RiskLevel.SAFE, RiskLevel.REVIEW, "keep", "garbage"]
    ) == {"safe": 2, "review": 2, "keep": 1}


def test_tweaks_must_come_from_the_catalogue() -> None:
    request = ActionRequest(type="apply_tweak", target_id="game_mode")
    assert validate_action(request, tweak_ids=("game_mode",)).allowed
    assert validate_action(request).reason == "unknown_tweak"
    verdicts = validate_actions([request], tweak_ids=("other",))
    assert verdicts[0].reason == "unknown_tweak"
    extra = ActionRequest(type="apply_tweak", target_id="game_mode", params={"value": 5})
    assert not validate_action(extra, tweak_ids=("game_mode",)).allowed
