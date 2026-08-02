from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from scripts import copilot_worker
from scripts.codex_worker import Usage, WorkerResult, WorkerSpec
from scripts.copilot_worker import (
    CopilotCliWorker,
    CopilotConfig,
    CopilotFallbackWorker,
    CopilotRoute,
    parse_copilot_jsonl,
    parse_copilot_result,
    parse_copilot_usage,
)
from scripts.ojw_controller import _result_payload


@pytest.fixture(autouse=True)
def _stub_full_project_sandbox(monkeypatch):
    monkeypatch.setattr(copilot_worker, "_copilot_auth_token", lambda: "test-copilot-token")
    monkeypatch.setattr(
        copilot_worker, "_sandbox_executable", lambda: "/usr/bin/sandbox-exec"
    )


def _config(tmp_path: Path, **overrides) -> CopilotConfig:
    payload = {
        "schema_version": 1,
        "provider_identity": "github_copilot",
        "routing_policy": "frontier_first",
        "enabled": True,
        "controller": "codex",
        "billing_fallback": "never",
        "additional_usage_budget_usd": 0,
        "stop_usage_when_budget_reached": True,
        "billing_guard_verified_at": "2026-07-18T12:00:00+01:00",
        "billing_guard_valid_until": "2026-08-01T00:00:00+01:00",
        "access_ends_at": "2026-08-01T00:00:00+01:00",
        "max_ai_credits_per_task": 30,
        "max_invocations_per_task": 1,
        "fallback_provider": "codex",
        "routes": {"implementation": {"model": "gpt-5.6-sol", "effort": "high"}},
    }
    payload.update(overrides)
    path = tmp_path / "copilot.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return CopilotConfig.load(path)


def _dynamic_config(tmp_path: Path, **overrides) -> CopilotConfig:
    payload = {
        "schema_version": 2,
        "provider_identity": "github_copilot",
        "routing_policy": "frontier_first",
        "enabled": True,
        "controller": "codex",
        "billing_fallback": "never",
        "additional_usage_budget_usd": 0,
        "stop_usage_when_budget_reached": True,
        "billing_guard_verified_at": "2026-07-18T12:00:00+01:00",
        "billing_guard_valid_until": "2026-08-01T00:00:00+01:00",
        "access_ends_at": "2026-08-01T00:00:00+01:00",
        "minimum_ai_credits_per_task": 30,
        "maximum_ai_credits_per_task": 300,
        "model_unit_costs": {"claude-opus-4.8-fast": 30},
        "max_invocations_per_task": 1,
        "fallback_provider": "codex",
        "routes": {
            "security": {
                "model": "claude-opus-4.8-fast",
                "effort": "max",
                "model_call_allowance": 8,
            }
        },
    }
    payload.update(overrides)
    path = tmp_path / "copilot-dynamic.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return CopilotConfig.load(path)


def _full_project_config(tmp_path: Path, **overrides) -> CopilotConfig:
    payload = {
        "schema_version": 3,
        "provider_identity": "github_copilot",
        "routing_policy": "frontier_first",
        "enabled": True,
        "controller": "codex",
        "billing_fallback": "never",
        "additional_usage_budget_usd": 0,
        "stop_usage_when_budget_reached": True,
        "billing_guard_verified_at": "2026-07-18T12:00:00+01:00",
        "billing_guard_valid_until": "2026-08-01T00:00:00+01:00",
        "access_ends_at": "2026-08-01T00:00:00+01:00",
        "minimum_ai_credits_per_task": 30,
        "maximum_ai_credits_per_task": 300,
        "model_unit_costs": {"gpt-5.6-sol": 0},
        "tool_compatibility": "full_project",
        "max_invocations_per_task": 1,
        "fallback_provider": "codex",
        "routes": {
            "implementation": {
                "model": "gpt-5.6-sol",
                "effort": "high",
                "model_call_allowance": 8,
            }
        },
    }
    payload.update(overrides)
    path = tmp_path / "copilot-full-project.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return CopilotConfig.load(path)


def _spec(tmp_path: Path, *, sandbox: str = "read-only") -> WorkerSpec:
    project = tmp_path / "project"
    project.mkdir(exist_ok=True)
    return WorkerSpec(
        task_id="ojw-test",
        route_id="attempt-1",
        prompt="Inspect the project and return bounded evidence.",
        cwd=project,
        project_root=project,
        overlay_dir=tmp_path / "overlay-attempt-1",
        model="gpt-5.6-terra",
        effort="medium",
        sandbox=sandbox,
        max_tokens=50_000,
    )


class FakeProcess:
    def __init__(self, stdout: str, stderr: str = "", returncode: int = 0) -> None:
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode
        self.pid = 12345

    def communicate(self, input=None, timeout=None):
        return self.stdout, self.stderr

    def kill(self) -> None:
        self.returncode = -9


def _output(*, proposed_files=None) -> str:
    result = {
        "status": "completed",
        "summary": "bounded result",
        "changed_files": [],
        "tests": [],
        "evidence": ["README.md"],
        "remaining_risk": None,
        "needs_user": False,
        "proposed_files": proposed_files or [],
    }
    return (
        "OJW_RESULT_BEGIN\n"
        + json.dumps(result)
        + "\nOJW_RESULT_END\n\n"
        + "AI Credits 15.66 (1m 33s)\n"
        + "Tokens     ↑ 435.6k (381.8k cached, 53.8k written) • ↓ 8.2k (3.2k reasoning)\n"
    )


def _completed_fallback(spec: WorkerSpec) -> WorkerResult:
    return WorkerResult(
        task_id=spec.task_id,
        route_id=spec.route_id,
        status="completed",
        termination_reason="success",
        started_at=2.0,
        finished_at=3.0,
        command=("codex",),
        structured_output={
            "status": "completed",
            "summary": "fallback",
            "changed_files": [],
            "tests": [],
            "evidence": [],
            "remaining_risk": None,
            "needs_user": False,
        },
        usage=Usage(input_tokens=100, output_tokens=10),
        diagnostics={
            "invocations": [
                {
                    "provider": "codex",
                    "role": "worker",
                    "model": spec.model,
                    "effort": spec.effort,
                    "status": "completed",
                    "termination_reason": "success",
                }
            ]
        },
    )


def test_config_requires_zero_budget_and_one_bounded_call(tmp_path) -> None:
    _config(tmp_path)
    with pytest.raises(ValueError, match="budget must be zero"):
        _config(tmp_path, additional_usage_budget_usd=1)
    with pytest.raises(ValueError, match="only once"):
        _config(tmp_path, max_invocations_per_task=2)


def test_command_credit_cap_scales_with_route_unit_cost(tmp_path) -> None:
    worker = CopilotCliWorker(
        _dynamic_config(tmp_path),
        "security",
        copilot_bin="copilot",
        now=lambda: datetime(2026, 7, 20, tzinfo=timezone.utc),
    )

    command = worker.build_command(_spec(tmp_path))

    assert command[command.index("--max-ai-credits") + 1] == "240"


def test_unit_cost_change_recalculates_the_cap_without_code_changes(tmp_path) -> None:
    config = _dynamic_config(
        tmp_path,
        model_unit_costs={"claude-opus-4.8-fast": 15},
    )

    assert config.ai_credit_cap("security") == 120


@pytest.mark.parametrize(
    ("unit_cost", "expected_cap"),
    ((1, 30), (50, 300)),
)
def test_dynamic_credit_cap_respects_cli_floor_and_task_ceiling(
    tmp_path, unit_cost, expected_cap
) -> None:
    config = _dynamic_config(
        tmp_path,
        model_unit_costs={"claude-opus-4.8-fast": unit_cost},
    )

    assert config.ai_credit_cap("security") == expected_cap


def test_dynamic_config_requires_a_unit_cost_for_every_route_model(tmp_path) -> None:
    with pytest.raises(ValueError, match="missing Copilot unit cost"):
        _dynamic_config(
            tmp_path,
            model_unit_costs={"gemini-3.1-pro-preview": 1},
        )


def test_checked_in_config_keeps_copilot_frontier_first() -> None:
    config = CopilotConfig.load(Path(__file__).parents[1] / "config/copilot-workers.json")

    assert config.routes["implementation"] == CopilotRoute(
        model="gpt-5.6-sol", effort="high", model_call_allowance=8
    )
    assert config.ai_credit_cap("architecture") == 120
    assert config.ai_credit_cap("security") == 240
    assert all(route.model != "kimi-k2.7-code" for route in config.routes.values())


def test_guard_closes_at_billing_expiry_and_missing_cli(tmp_path) -> None:
    config = _config(tmp_path)
    before = datetime(2026, 7, 31, 22, 59, tzinfo=timezone.utc)
    after = datetime(2026, 7, 31, 23, 0, tzinfo=timezone.utc)
    assert config.guard_reason("implementation", now=before, copilot_bin="copilot") is None
    assert (
        config.guard_reason("implementation", now=after, copilot_bin="copilot") == "access_expired"
    )
    assert config.guard_reason("implementation", now=before, copilot_bin=None) == "cli_unavailable"


def test_usage_and_marker_parser_match_live_cli_shape() -> None:
    stream = _output()
    usage, credits = parse_copilot_usage(stream)
    assert credits == 15.66
    assert usage == Usage(
        input_tokens=435_600,
        cached_input_tokens=381_800,
        output_tokens=8_200,
        reasoning_output_tokens=3_200,
    )
    assert parse_copilot_result(stream)["summary"] == "bounded result"


def test_jsonl_parser_uses_final_assistant_message_after_tool_calls() -> None:
    final = _output().split("\n\nChanges", 1)[0]
    stream = "\n".join(
        (
            json.dumps(
                {
                    "type": "assistant.message",
                    "data": {
                        "model": "gpt-5.6-sol",
                        "content": "",
                        "outputTokens": 84,
                        "toolRequests": [{"name": "view"}],
                    },
                }
            ),
            json.dumps(
                {
                    "type": "assistant.message",
                    "data": {
                        "model": "gpt-5.6-sol",
                        "content": final,
                        "outputTokens": 186,
                        "toolRequests": [],
                    },
                }
            ),
            json.dumps({"type": "result", "usage": {"premiumRequests": 1}, "exitCode": 0}),
        )
    )
    parsed = parse_copilot_jsonl(stream)
    assert parsed.model_calls == 2
    assert parsed.premium_requests == 1
    assert parsed.usage.output_tokens == 270
    assert parse_copilot_result(parsed.final_content)["summary"] == "bounded result"


def test_jsonl_usage_is_persisted_in_the_invocation_trace(tmp_path) -> None:
    stream = "\n".join(
        (
            json.dumps(
                {
                    "type": "assistant.message",
                    "data": {
                        "model": "claude-opus-4.8-fast",
                        "content": _output(),
                        "outputTokens": 186,
                        "toolRequests": [],
                    },
                }
            ),
            json.dumps(
                {"type": "result", "usage": {"premiumRequests": 30}, "exitCode": 0}
            ),
        )
    )
    worker = CopilotCliWorker(
        _dynamic_config(tmp_path),
        "security",
        copilot_bin="copilot",
        popen_factory=lambda *args, **kwargs: FakeProcess(stream),
        now=lambda: datetime(2026, 7, 20, tzinfo=timezone.utc),
    )

    result = worker.run(_spec(tmp_path))

    invocation = result.diagnostics["invocations"][0]
    assert invocation["model_calls"] == 1
    assert invocation["premium_requests"] == 30
    assert invocation["ai_credit_cap"] == 240


def test_read_only_worker_uses_narrow_permissions_and_records_usage(tmp_path) -> None:
    captured = {}

    def popen(command, **kwargs):
        captured["command"] = command
        captured["kwargs"] = kwargs
        return FakeProcess(_output())

    worker = CopilotCliWorker(
        _config(tmp_path),
        "implementation",
        copilot_bin="/usr/local/bin/copilot",
        popen_factory=popen,
        base_environment={"HOME": str(tmp_path), "GH_TOKEN": "must-not-leak"},
        now=lambda: datetime(2026, 7, 20, tzinfo=timezone.utc),
    )
    result = worker.run(_spec(tmp_path))

    assert result.status == "completed"
    assert result.usage.input_tokens == 435_600
    assert result.diagnostics["ai_credits"] == 15.66
    command = captured["command"]
    assert "--deny-tool=shell" in command
    assert "--deny-tool=write" in command
    assert "--deny-tool=url" in command
    assert "--disable-builtin-mcps" in command
    assert "--no-remote" in command
    assert "--max-ai-credits" in command
    assert command[command.index("--output-format") + 1] == "json"
    assert command[command.index("-C") + 1] == str(_spec(tmp_path).project_root)
    assert "--allow-all-paths" not in command
    assert captured["kwargs"]["shell"] is False
    assert "GH_TOKEN" not in captured["kwargs"]["env"]
    assert captured["kwargs"]["env"]["GITHUB_COPILOT_PROMPT_MODE_REPO_HOOKS"] == "false"


def test_full_project_worker_exposes_local_engineering_tools_in_an_isolated_copy(
    tmp_path,
) -> None:
    captured = {}
    spec = _spec(tmp_path, sandbox="workspace-write")
    (spec.project_root / "app.py").write_text("value = 1\n", encoding="utf-8")

    def popen(command, **kwargs):
        captured["command"] = command
        captured["kwargs"] = kwargs
        isolated_root = Path(kwargs["cwd"])
        assert isolated_root != spec.project_root
        assert (isolated_root / "app.py").read_text(encoding="utf-8") == "value = 1\n"
        return FakeProcess(_output())

    worker = CopilotCliWorker(
        _full_project_config(tmp_path),
        "implementation",
        copilot_bin="/usr/local/bin/copilot",
        popen_factory=popen,
        now=lambda: datetime(2026, 7, 20, tzinfo=timezone.utc),
    )

    result = worker.run(spec)

    assert result.status == "completed"
    command = captured["command"]
    assert command[:2] == ["/usr/bin/sandbox-exec", "-p"]
    profile = command[2]
    assert "(deny file-write*)" in profile
    assert str(spec.project_root) not in profile
    assert str(captured["kwargs"]["cwd"]) in profile
    assert "--allow-all-tools" in command
    assert "--allow-all-urls" not in command
    assert "--deny-tool=shell" not in command
    assert "--deny-tool=write" not in command
    assert "--deny-tool=url" in command
    assert "--mode" not in command
    assert "--disallow-temp-dir" not in command
    assert "--allow-all-paths" not in command
    assert "--disable-builtin-mcps" in command
    assert "--secret-env-vars=COPILOT_GITHUB_TOKEN" in command
    assert command[command.index("-C") + 1] == captured["kwargs"]["cwd"]
    assert captured["kwargs"]["env"]["COPILOT_GITHUB_TOKEN"] == "test-copilot-token"
    assert captured["kwargs"]["env"]["HOME"] != str(Path.home())
    assert captured["kwargs"]["env"]["TMPDIR"].startswith(
        captured["kwargs"]["env"]["HOME"]
    )
    assert not Path(captured["kwargs"]["cwd"]).exists()


def test_full_project_worker_fails_closed_without_an_os_sandbox(tmp_path, monkeypatch) -> None:
    spec = _spec(tmp_path, sandbox="workspace-write")
    (spec.project_root / "app.py").write_text("value = 1\n", encoding="utf-8")
    calls = 0

    def popen(command, **kwargs):
        nonlocal calls
        calls += 1
        return FakeProcess(_output())

    monkeypatch.setattr(copilot_worker, "_sandbox_executable", lambda: None)
    worker = CopilotCliWorker(
        _full_project_config(tmp_path),
        "implementation",
        copilot_bin="copilot",
        popen_factory=popen,
        now=lambda: datetime(2026, 7, 20, tzinfo=timezone.utc),
    )

    result = worker.run(spec)

    assert calls == 0
    assert result.status == "failed"
    assert result.termination_reason == "full_project_os_sandbox_unavailable"


def test_full_project_worker_fails_closed_without_scoped_auth(tmp_path, monkeypatch) -> None:
    spec = _spec(tmp_path, sandbox="workspace-write")
    calls = 0

    def popen(command, **kwargs):
        nonlocal calls
        calls += 1
        return FakeProcess(_output())

    monkeypatch.setattr(copilot_worker, "_copilot_auth_token", lambda: None)
    worker = CopilotCliWorker(
        _full_project_config(tmp_path),
        "implementation",
        copilot_bin="copilot",
        popen_factory=popen,
        now=lambda: datetime(2026, 7, 20, tzinfo=timezone.utc),
    )

    result = worker.run(spec)

    assert calls == 0
    assert result.status == "failed"
    assert result.termination_reason == "copilot_sandbox_auth_unavailable"


def test_macos_full_project_profile_blocks_host_reads_and_writes(tmp_path) -> None:
    sandbox = copilot_worker._sandbox_executable()
    if sandbox is None:
        pytest.skip("macOS sandbox-exec is unavailable")
    allowed = tmp_path / "allowed"
    runtime_home = tmp_path / "runtime-home"
    allowed.mkdir()
    runtime_home.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("outside-secret\n", encoding="utf-8")
    profile = copilot_worker._macos_sandbox_profile(
        allowed, runtime_home, home_root=tmp_path
    )
    script = (
        "import json, pathlib, sys; "
        "allowed, outside, blocked_write = map(pathlib.Path, sys.argv[1:]); "
        "read_blocked = False; write_blocked = False; "
        "\ntry:\n outside.read_text()\nexcept PermissionError:\n read_blocked = True\n"
        "try:\n blocked_write.write_text('bad')\nexcept PermissionError:\n write_blocked = True\n"
        "(allowed / 'ok.txt').write_text('ok'); "
        "print(json.dumps({'read_blocked': read_blocked, 'write_blocked': write_blocked}))"
    )

    completed = subprocess.run(
        [
            sandbox,
            "-p",
            profile,
            sys.executable,
            "-c",
            script,
            str(allowed),
            str(outside),
            str(tmp_path / "blocked.txt"),
        ],
        check=False,
        capture_output=True,
        text=True,
        cwd=allowed,
        timeout=10,
    )

    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout) == {
        "read_blocked": True,
        "write_blocked": True,
    }
    assert (allowed / "ok.txt").read_text(encoding="utf-8") == "ok"
    assert not (tmp_path / "blocked.txt").exists()


def test_full_project_worker_stages_direct_file_edits_without_applying_them(tmp_path) -> None:
    spec = _spec(tmp_path, sandbox="workspace-write")
    (spec.project_root / "app.py").write_text("value = 1\n", encoding="utf-8")

    def popen(command, **kwargs):
        isolated_root = Path(kwargs["cwd"])
        (isolated_root / "app.py").write_text("value = 2\n", encoding="utf-8")
        (isolated_root / "test_app.py").write_text(
            "def test_value():\n    assert 2 == 2\n", encoding="utf-8"
        )
        return FakeProcess(_output())

    worker = CopilotCliWorker(
        _full_project_config(tmp_path),
        "implementation",
        copilot_bin="copilot",
        popen_factory=popen,
        now=lambda: datetime(2026, 7, 20, tzinfo=timezone.utc),
    )

    result = worker.run(spec)

    assert result.status == "completed"
    assert result.structured_output["changed_files"] == ["app.py", "test_app.py"]
    assert (spec.overlay_dir / "app.py").read_text(encoding="utf-8") == "value = 2\n"
    assert (spec.overlay_dir / "test_app.py").is_file()
    assert (spec.project_root / "app.py").read_text(encoding="utf-8") == "value = 1\n"
    assert not (spec.project_root / "test_app.py").exists()


def test_full_project_capture_ignores_redundant_model_proposal_envelope(tmp_path) -> None:
    spec = _spec(tmp_path, sandbox="workspace-write")
    (spec.project_root / "app.py").write_text("value = 1\n", encoding="utf-8")

    def popen(command, **kwargs):
        (Path(kwargs["cwd"]) / "app.py").write_text("value = 2\n", encoding="utf-8")
        return FakeProcess(_output(proposed_files=[{"path": "app.py"}]))

    worker = CopilotCliWorker(
        _full_project_config(tmp_path),
        "implementation",
        copilot_bin="copilot",
        popen_factory=popen,
        now=lambda: datetime(2026, 7, 20, tzinfo=timezone.utc),
    )

    result = worker.run(spec)

    assert result.status == "completed"
    assert result.structured_output["changed_files"] == ["app.py"]
    assert (spec.overlay_dir / "app.py").read_text(encoding="utf-8") == "value = 2\n"


def test_full_project_worker_rejects_deletions_from_the_isolated_copy(tmp_path) -> None:
    spec = _spec(tmp_path, sandbox="workspace-write")
    live = spec.project_root / "app.py"
    live.write_text("keep = True\n", encoding="utf-8")

    def popen(command, **kwargs):
        (Path(kwargs["cwd"]) / "app.py").unlink()
        return FakeProcess(_output())

    worker = CopilotCliWorker(
        _full_project_config(tmp_path),
        "implementation",
        copilot_bin="copilot",
        popen_factory=popen,
        now=lambda: datetime(2026, 7, 20, tzinfo=timezone.utc),
    )

    result = worker.run(spec)

    assert result.status == "failed"
    assert result.termination_reason == "proposal_deletion_denied"
    assert live.read_text(encoding="utf-8") == "keep = True\n"


def test_checked_in_copilot_config_enables_full_project_tool_compatibility() -> None:
    config = CopilotConfig.load(
        Path(__file__).resolve().parents[1] / "config" / "copilot-workers.json"
    )

    assert config.tool_compatibility == "full_project"


def test_full_project_copy_excludes_credentials_and_sensitive_paths(tmp_path) -> None:
    spec = _spec(tmp_path, sandbox="workspace-write")
    (spec.project_root / "safe.py").write_text("safe = True\n", encoding="utf-8")
    (spec.project_root / ".env").write_text("TOKEN=hidden\n", encoding="utf-8")
    credential_dir = spec.project_root / ".ssh"
    credential_dir.mkdir()
    (credential_dir / "id_rsa").write_text("secret\n", encoding="utf-8")

    def popen(command, **kwargs):
        isolated_root = Path(kwargs["cwd"])
        assert (isolated_root / "safe.py").is_file()
        assert not (isolated_root / ".env").exists()
        assert not (isolated_root / ".ssh").exists()
        return FakeProcess(_output())

    worker = CopilotCliWorker(
        _full_project_config(tmp_path),
        "implementation",
        copilot_bin="copilot",
        popen_factory=popen,
        now=lambda: datetime(2026, 7, 20, tzinfo=timezone.utc),
    )

    assert worker.run(spec).status == "completed"


def test_full_project_copy_limit_fails_before_a_model_call(tmp_path, monkeypatch) -> None:
    spec = _spec(tmp_path, sandbox="workspace-write")
    (spec.project_root / "one.py").write_text("one = 1\n", encoding="utf-8")
    (spec.project_root / "two.py").write_text("two = 2\n", encoding="utf-8")
    monkeypatch.setattr(copilot_worker, "MAX_COPILOT_PROJECT_FILES", 1, raising=False)
    calls = 0

    def popen(command, **kwargs):
        nonlocal calls
        calls += 1
        return FakeProcess(_output())

    worker = CopilotCliWorker(
        _full_project_config(tmp_path),
        "implementation",
        copilot_bin="copilot",
        popen_factory=popen,
        now=lambda: datetime(2026, 7, 20, tzinfo=timezone.utc),
    )

    result = worker.run(spec)

    assert calls == 0
    assert result.status == "failed"
    assert result.termination_reason == "project_copy_limit"
    assert not list(tmp_path.glob("copilot-project-*"))


def test_full_project_workspace_root_is_rejected_before_copy_or_model(tmp_path) -> None:
    spec = _spec(tmp_path)
    (spec.project_root / "safe.py").write_text("safe = True\n", encoding="utf-8")
    calls = 0

    def popen(command, **kwargs):
        nonlocal calls
        calls += 1
        return FakeProcess(_output())

    worker = CopilotCliWorker(
        _full_project_config(tmp_path),
        "implementation",
        copilot_bin="copilot",
        popen_factory=popen,
        now=lambda: datetime(2026, 7, 20, tzinfo=timezone.utc),
        workspace_root=spec.project_root,
    )

    result = worker.run(spec)

    assert calls == 0
    assert result.status == "failed"
    assert result.termination_reason == "workspace_root_copy_denied"
    assert not list(tmp_path.glob("copilot-project-*"))


def test_workspace_root_copy_guard_falls_back_to_codex_once(tmp_path) -> None:
    spec = _spec(tmp_path)
    primary = CopilotCliWorker(
        _full_project_config(tmp_path),
        "implementation",
        copilot_bin="copilot",
        popen_factory=lambda *args, **kwargs: pytest.fail("Copilot must not launch"),
        now=lambda: datetime(2026, 7, 20, tzinfo=timezone.utc),
        workspace_root=spec.project_root,
    )

    class Fallback:
        calls = 0

        def run(self, fallback_spec):
            self.calls += 1
            return _completed_fallback(fallback_spec)

    fallback = Fallback()
    result = CopilotFallbackWorker(primary, fallback).run(spec)

    assert fallback.calls == 1
    assert result.status == "completed"
    assert result.diagnostics["execution_provider"] == "codex"
    assert result.diagnostics["copilot_fallback"]["termination_reason"] == (
        "workspace_root_copy_denied"
    )


def test_full_project_copy_setup_has_its_own_time_bound(tmp_path, monkeypatch) -> None:
    spec = _spec(tmp_path)
    (spec.project_root / "one.py").write_text("one = 1\n", encoding="utf-8")
    monkeypatch.setattr(copilot_worker, "MAX_COPILOT_COPY_SECONDS", 1.0, raising=False)
    monotonic_values = iter((0.0, 0.0, 2.0))
    calls = 0

    def popen(command, **kwargs):
        nonlocal calls
        calls += 1
        return FakeProcess(_output())

    worker = CopilotCliWorker(
        _full_project_config(tmp_path),
        "implementation",
        copilot_bin="copilot",
        popen_factory=popen,
        now=lambda: datetime(2026, 7, 20, tzinfo=timezone.utc),
        monotonic=lambda: next(monotonic_values),
    )

    result = worker.run(spec)

    assert calls == 0
    assert result.status == "failed"
    assert result.termination_reason == "project_copy_timeout"
    assert not list(tmp_path.glob("copilot-project-*"))


def test_workspace_write_is_staged_not_applied(tmp_path) -> None:
    spec = _spec(tmp_path, sandbox="workspace-write")

    def popen(command, **kwargs):
        return FakeProcess(
            _output(proposed_files=[{"path": "src/example.py", "content": "value = 1\n"}])
        )

    worker = CopilotCliWorker(
        _config(tmp_path),
        "implementation",
        copilot_bin="copilot",
        popen_factory=popen,
        now=lambda: datetime(2026, 7, 20, tzinfo=timezone.utc),
    )
    result = worker.run(spec)

    assert result.status == "completed"
    assert result.structured_output["changed_files"] == ["src/example.py"]
    assert (spec.overlay_dir / "src" / "example.py").read_text() == "value = 1\n"
    assert not (spec.project_root / "src" / "example.py").exists()


def test_read_only_result_may_omit_write_only_proposal_envelope(tmp_path) -> None:
    payload = json.loads(
        _output().split("OJW_RESULT_BEGIN\n", 1)[1].split("\nOJW_RESULT_END", 1)[0]
    )
    payload.pop("proposed_files")
    stdout = (
        "OJW_RESULT_BEGIN\n"
        + json.dumps(payload)
        + "\nOJW_RESULT_END\nAI Credits 1.0\n"
    )
    worker = CopilotCliWorker(
        _config(tmp_path),
        "implementation",
        copilot_bin="copilot",
        popen_factory=lambda *args, **kwargs: FakeProcess(stdout),
        now=lambda: datetime(2026, 7, 20, tzinfo=timezone.utc),
    )

    assert worker.run(_spec(tmp_path)).status == "completed"


def test_structured_copilot_citations_are_normalised(tmp_path) -> None:
    payload = json.loads(
        _output().split("OJW_RESULT_BEGIN\n", 1)[1].split("\nOJW_RESULT_END", 1)[0]
    )
    payload["evidence"] = [
        {"source": "README.md", "lines": "3", "quote": "bounded proof"}
    ]
    stdout = (
        "OJW_RESULT_BEGIN\n"
        + json.dumps(payload)
        + "\nOJW_RESULT_END\nAI Credits 1.0\n"
    )
    worker = CopilotCliWorker(
        _config(tmp_path),
        "implementation",
        copilot_bin="copilot",
        popen_factory=lambda *args, **kwargs: FakeProcess(stdout),
        now=lambda: datetime(2026, 7, 20, tzinfo=timezone.utc),
    )

    result = worker.run(_spec(tmp_path))

    assert result.status == "completed"
    assert result.structured_output["evidence"] == [
        "README.md:3 - bounded proof"
    ]


def test_credit_limit_falls_back_once_and_clears_partial_overlay(tmp_path) -> None:
    spec = _spec(tmp_path, sandbox="workspace-write")
    spec.overlay_dir.mkdir()
    (spec.overlay_dir / "partial.txt").write_text("partial\n", encoding="utf-8")

    class LimitedPrimary:
        route = type("Route", (), {"model": "gpt-5.6-sol", "effort": "max"})()

        def run(self, _spec):
            return WorkerResult(
                task_id=spec.task_id,
                route_id=spec.route_id,
                status="failed",
                termination_reason="ai_credit_limit",
                started_at=1.0,
                finished_at=2.0,
                command=("copilot",),
                usage=Usage(input_tokens=1000, output_tokens=100),
                diagnostics={
                    "invocations": [
                        {
                            "provider": "copilot",
                            "role": "worker",
                            "model": "gpt-5.6-sol",
                            "effort": "max",
                            "status": "failed",
                            "termination_reason": "ai_credit_limit",
                        }
                    ]
                },
            )

    class Fallback:
        calls = 0

        def run(self, fallback_spec):
            self.calls += 1
            assert not fallback_spec.overlay_dir.exists()
            return _completed_fallback(fallback_spec)

    fallback = Fallback()
    result = CopilotFallbackWorker(LimitedPrimary(), fallback).run(spec)

    assert fallback.calls == 1
    assert result.status == "completed"
    assert result.usage.total_tokens == 1_210
    assert [item["provider"] for item in result.diagnostics["invocations"]] == [
        "copilot",
        "codex",
    ]
    assert result.diagnostics["copilot_fallback"]["termination_reason"] == "ai_credit_limit"
    assert _result_payload(result)["copilot_fallback"]["error_code"] == "ai_credit_limit"


def test_repo_hook_configuration_fails_closed_before_a_model_call(tmp_path) -> None:
    spec = _spec(tmp_path)
    hooks = spec.project_root / ".github" / "hooks"
    hooks.mkdir(parents=True)
    (hooks / "prompt.json").write_text("{}\n", encoding="utf-8")
    calls = 0

    def popen(*args, **kwargs):
        nonlocal calls
        calls += 1
        return FakeProcess(_output())

    worker = CopilotCliWorker(
        _config(tmp_path),
        "implementation",
        copilot_bin="copilot",
        popen_factory=popen,
        now=lambda: datetime(2026, 7, 20, tzinfo=timezone.utc),
    )
    result = worker.run(spec)

    assert calls == 0
    assert result.status == "failed"
    assert result.termination_reason == "copilot_hooks_present"


def test_subprocess_timeout_is_a_bounded_failure(tmp_path) -> None:
    class TimeoutProcess(FakeProcess):
        calls = 0

        def communicate(self, input=None, timeout=None):
            self.calls += 1
            if self.calls == 1:
                raise subprocess.TimeoutExpired("copilot", timeout)
            return "", "timed out"

    worker = CopilotCliWorker(
        _config(tmp_path),
        "implementation",
        copilot_bin="copilot",
        popen_factory=lambda *args, **kwargs: TimeoutProcess(""),
        process_group_terminator=lambda process: None,
        now=lambda: datetime(2026, 7, 20, tzinfo=timezone.utc),
    )
    result = worker.run(_spec(tmp_path))

    assert result.status == "timeout"
    assert result.termination_reason == "time_limit"
