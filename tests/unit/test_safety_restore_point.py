"""Restore-point helper: OS gate, privilege gate and command construction."""

from __future__ import annotations

import subprocess
from collections.abc import Sequence

import pytest

from tidyai.safety import RestorePointResult, create_restore_point, is_admin
from tidyai.safety import restore_point as module
from tidyai.safety.restore_point import sanitize_description

_UNSET = object()


class FakeRunner:
    def __init__(
        self,
        returncode: int = 0,
        stderr: str = "",
        stdout: str = "",
        result: object = _UNSET,
    ) -> None:
        self.returncode = returncode
        self.stderr = stderr
        self.stdout = stdout
        self.result = result
        self.calls: list[tuple[list[str], float]] = []

    def __call__(
        self, command: Sequence[str], timeout: float
    ) -> subprocess.CompletedProcess[str] | None:
        self.calls.append((list(command), timeout))
        if self.result is not _UNSET:
            return self.result  # type: ignore[return-value]
        return subprocess.CompletedProcess(
            list(command), self.returncode, stdout=self.stdout, stderr=self.stderr
        )


def test_restore_point_result_availability() -> None:
    assert RestorePointResult(created=True).available is True
    assert RestorePointResult(created=False).available is False


def test_sanitize_description_keeps_safe_characters() -> None:
    assert sanitize_description("TidyAI (checkpoint) - 2026_11") == "TidyAI (checkpoint) - 2026_11"


def test_sanitize_description_strips_dangerous_characters() -> None:
    assert sanitize_description("a'; Remove-Item C:\\ -Recurse; '") == "a Remove-Item C -Recurse"


def test_sanitize_description_collapses_whitespace() -> None:
    assert sanitize_description("  many     spaces   ") == "many spaces"


def test_sanitize_description_truncates() -> None:
    assert len(sanitize_description("x" * 200)) == 60


def test_sanitize_description_has_a_fallback() -> None:
    assert sanitize_description("'''") == "TidyAI checkpoint"
    assert sanitize_description("") == "TidyAI checkpoint"


def test_is_admin_is_false_off_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module.sys, "platform", "linux")
    assert is_admin() is False


@pytest.mark.skipif(module.sys.platform != "win32", reason="needs Windows ctypes")
def test_is_admin_uses_shell32(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeShell:
        @staticmethod
        def IsUserAnAdmin() -> int:
            return 1

    class FakeWindll:
        shell32 = FakeShell

    monkeypatch.setattr(module.ctypes, "windll", FakeWindll, raising=False)
    assert is_admin() is True


def test_create_restore_point_requires_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module.sys, "platform", "linux")
    result = create_restore_point(admin_checker=lambda: True)
    assert result.created is False
    assert result.reason == "unsupported_os"


def test_create_restore_point_requires_admin(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module.sys, "platform", "win32")
    runner = FakeRunner()
    result = create_restore_point(runner=runner, admin_checker=lambda: False)
    assert result.created is False
    assert result.reason == "admin_required"
    assert runner.calls == []


def test_create_restore_point_survives_admin_check_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(module.sys, "platform", "win32")

    def broken() -> bool:
        raise RuntimeError("no token")

    result = create_restore_point(runner=FakeRunner(), admin_checker=broken)
    assert result.created is False
    assert result.reason == "admin_required"


def test_create_restore_point_reports_runner_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(module.sys, "platform", "win32")
    runner = FakeRunner(result=None)
    result = create_restore_point(runner=runner, admin_checker=lambda: True)
    assert result.created is False
    assert result.reason == "runner_failed"


def test_create_restore_point_reports_checkpoint_stderr(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(module.sys, "platform", "win32")
    runner = FakeRunner(returncode=1, stderr="System protection is disabled")
    result = create_restore_point(runner=runner, admin_checker=lambda: True)
    assert result.created is False
    assert result.reason == "checkpoint_failed"
    assert result.details == "System protection is disabled"


def test_create_restore_point_falls_back_to_stdout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(module.sys, "platform", "win32")
    runner = FakeRunner(returncode=1, stdout="  access denied  ")
    result = create_restore_point(runner=runner, admin_checker=lambda: True)
    assert result.details == "access denied"


def test_create_restore_point_reports_empty_details(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(module.sys, "platform", "win32")
    result = create_restore_point(runner=FakeRunner(returncode=1), admin_checker=lambda: True)
    assert result.reason == "checkpoint_failed"
    assert result.details == ""


def test_create_restore_point_success_uses_sanitised_description(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(module.sys, "platform", "win32")
    runner = FakeRunner()
    result = create_restore_point(
        "TidyAI 'before clean'; rm -rf",
        runner=runner,
        admin_checker=lambda: True,
        timeout=42.0,
    )
    assert result.created is True
    assert result.reason == "created"
    assert result.details == "TidyAI before clean rm -rf"
    command, timeout = runner.calls[0]
    assert command[0] == "powershell"
    assert "-NonInteractive" in command
    assert timeout == 42.0
    script = command[-1]
    assert "Checkpoint-Computer" in script
    assert "before clean" in script
    assert "';" not in script


def test_default_runner_swallows_os_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    def failing_run(*args: object, **kwargs: object) -> None:
        raise OSError("powershell missing")

    monkeypatch.setattr(module.subprocess, "run", failing_run)
    assert module._default_runner(["powershell", "-Command", "x"], 1.0) is None


def test_default_runner_swallows_subprocess_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    def failing_run(*args: object, **kwargs: object) -> None:
        raise subprocess.SubprocessError("bad")

    monkeypatch.setattr(module.subprocess, "run", failing_run)
    assert module._default_runner(["powershell"], 1.0) is None
