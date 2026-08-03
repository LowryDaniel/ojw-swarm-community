from __future__ import annotations

import importlib
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

claude_worker = importlib.import_module("claude_worker")
codex_worker = importlib.import_module("codex_worker")
routing_policy = importlib.import_module("routing_policy")

ROOT = Path(__file__).resolve().parents[1]
POLICY = ROOT / "config" / "model-routing-policy.json"

RESULT_ENVELOPE = (
    "OJW_RESULT_BEGIN\n"
    '{"status":"completed","summary":"add subtracts instead of adding",'
    '"changed_files":[],"tests":[],"evidence":["calc.py:2 - return a - b"],'
    '"remaining_risk":null,"needs_user":false,"proposed_files":[]}\n'
    "OJW_RESULT_END"
)


def _profile(name: str = "claude"):
    return routing_policy.RoutingPolicy.load(POLICY, profile=name).profile


def _spec(tmp_path: Path, *, sandbox: str = "read-only") -> codex_worker.WorkerSpec:
    project = tmp_path / "proj"
    project.mkdir(parents=True, exist_ok=True)
    (project / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    overlay = tmp_path / "task" / "overlay"
    overlay.mkdir(parents=True, exist_ok=True)
    return codex_worker.WorkerSpec(
        task_id="task-1",
        route_id="route-1",
        prompt="Check add()",
        cwd=project,
        project_root=project,
        model="claude-sonnet-5",
        effort="medium",
        sandbox=sandbox,
        overlay_dir=overlay,
        timeout_seconds=60,
    )


class _FakeProcess:
    def __init__(self, stdout: str, stderr: str = "", returncode: int = 0) -> None:
        self._stdout = stdout
        self._stderr = stderr
        self.returncode = returncode
        self.pid = 4242
        self.received_input: str | None = None

    def communicate(self, input: str | None = None, timeout: float | None = None):
        self.received_input = input
        return self._stdout, self._stderr

    def kill(self) -> None:  # pragma: no cover - defensive
        pass


def _envelope(result_text: str, *, is_error: bool = False, status: int | None = None) -> str:
    payload = {
        "type": "result",
        "is_error": is_error,
        "result": result_text,
        "usage": {"input_tokens": 120, "output_tokens": 45, "cache_read_input_tokens": 10},
    }
    if status is not None:
        payload["api_error_status"] = status
    return json.dumps(payload)


def _worker(tmp_path: Path, process: _FakeProcess | None = None, **kwargs):
    captured: dict = {}

    def popen_factory(command, **popen_kwargs):
        captured["command"] = command
        captured["kwargs"] = popen_kwargs
        return process or _FakeProcess(_envelope(RESULT_ENVELOPE))

    worker = claude_worker.ClaudeCliWorker(
        _profile(),
        kwargs.pop("task_kind", "research"),
        claude_bin="/usr/bin/claude",
        popen_factory=popen_factory,
        workspace_root=None,
        **kwargs,
    )
    return worker, captured


# ---- command construction -----------------------------------------------


def test_command_places_variadic_denied_tools_last(tmp_path: Path) -> None:
    worker, _ = _worker(tmp_path)
    command = worker.build_command(_spec(tmp_path))
    # --disallowed-tools consumes every following argument, so anything after it
    # would be silently swallowed. This is a real bug that shipped once already.
    assert command[-3] == "--disallowed-tools"
    assert command[-2:] == ["WebFetch", "WebSearch"]


def test_prompt_is_delivered_on_stdin_not_as_an_argument(tmp_path: Path) -> None:
    worker, captured = _worker(tmp_path)
    spec = _spec(tmp_path)
    result = worker.run(spec)
    assert result.status == "completed"
    assert "<task_packet>" not in " ".join(captured["command"])


def test_read_only_task_uses_plan_permission_mode(tmp_path: Path) -> None:
    worker, _ = _worker(tmp_path)
    command = worker.build_command(_spec(tmp_path, sandbox="read-only"))
    assert command[command.index("--permission-mode") + 1] == "plan"


def test_write_task_uses_accept_edits(tmp_path: Path) -> None:
    worker, _ = _worker(tmp_path)
    command = worker.build_command(_spec(tmp_path, sandbox="workspace-write"))
    assert command[command.index("--permission-mode") + 1] == "acceptEdits"


def test_command_isolates_the_subordinate_from_ambient_configuration(tmp_path: Path) -> None:
    worker, _ = _worker(tmp_path)
    command = worker.build_command(_spec(tmp_path))
    for flag in (
        "--strict-mcp-config",
        "--disable-slash-commands",
        "--no-session-persistence",
        "--setting-sources",
    ):
        assert flag in command


def test_command_carries_a_hard_spend_cap(tmp_path: Path) -> None:
    worker, _ = _worker(tmp_path)
    command = worker.build_command(_spec(tmp_path))
    budget = float(command[command.index("--max-budget-usd") + 1])
    assert 0 < budget <= claude_worker.MAX_BUDGET_USD


def test_command_does_not_forward_controller_max_tokens_to_claude_cli(tmp_path: Path) -> None:
    worker, _ = _worker(tmp_path)
    command = worker.build_command(_spec(tmp_path))
    # The controller's cumulative context allowance is enforced after a run;
    # this CLI worker does not pass it through as an output-token flag.
    assert "--max-tokens" not in command


def test_plan_authenticated_cli_never_receives_metered_anthropic_credentials(
    tmp_path: Path,
) -> None:
    worker, captured = _worker(
        tmp_path,
        base_environment={
            "HOME": "/tmp/test-home",
            "PATH": "/usr/bin",
            "ANTHROPIC_API_KEY": "must-not-reach-claude",
            "ANTHROPIC_AUTH_TOKEN": "must-not-reach-claude",
            "CLAUDE_CODE_USE_BEDROCK": "1",
            "CLAUDE_CODE_USE_VERTEX": "1",
            "ANTHROPIC_BASE_URL": "https://paid.example.invalid",
        },
    )

    assert worker.run(_spec(tmp_path)).status == "completed"
    child_environment = captured["kwargs"]["env"]
    assert child_environment["HOME"] == "/tmp/test-home"
    for name in (
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "CLAUDE_CODE_USE_BEDROCK",
        "CLAUDE_CODE_USE_VERTEX",
        "ANTHROPIC_BASE_URL",
    ):
        assert name not in child_environment


def test_budget_is_clamped_to_the_ceiling(tmp_path: Path) -> None:
    worker, _ = _worker(
        tmp_path, config=claude_worker.ClaudeConfig(budget_usd=10_000.0)
    )
    command = worker.build_command(_spec(tmp_path))
    assert float(command[command.index("--max-budget-usd") + 1]) == claude_worker.MAX_BUDGET_USD


def test_effort_reaching_the_worker_is_a_real_cli_effort(tmp_path: Path) -> None:
    worker, _ = _worker(tmp_path, task_kind="security")
    command = worker.build_command(_spec(tmp_path))
    assert command[command.index("--effort") + 1] in claude_worker.ALLOWED_CLI_EFFORTS


# ---- guards --------------------------------------------------------------


def test_missing_cli_closes_the_guard(tmp_path: Path) -> None:
    worker = claude_worker.ClaudeCliWorker(_profile(), "research", claude_bin=None)
    assert worker.guard_reason() == "claude_cli_unavailable"
    result = worker.run(_spec(tmp_path))
    assert result.status == "failed"
    assert result.termination_reason == "claude_cli_unavailable"


def test_disabled_worker_refuses_to_run(tmp_path: Path) -> None:
    worker, _ = _worker(tmp_path, config=claude_worker.ClaudeConfig(enabled=False))
    assert worker.guard_reason() == "claude_worker_disabled"


def test_unsupported_effort_is_rejected(tmp_path: Path) -> None:
    worker = claude_worker.ClaudeCliWorker(
        _profile(),
        "research",
        route=claude_worker.ClaudeRoute("sonnet", "cosmic"),
        claude_bin="/usr/bin/claude",
    )
    assert worker.guard_reason() == "claude_effort_unsupported"


def test_hostile_model_name_is_rejected(tmp_path: Path) -> None:
    worker = claude_worker.ClaudeCliWorker(
        _profile(),
        "research",
        route=claude_worker.ClaudeRoute("--dangerously-skip-permissions", "low"),
        claude_bin="/usr/bin/claude",
    )
    assert worker.guard_reason() == "claude_model_rejected"


def test_worker_requires_an_overlay(tmp_path: Path) -> None:
    worker, _ = _worker(tmp_path)
    spec = _spec(tmp_path)
    result = worker.run(
        codex_worker.WorkerSpec(**{**spec.__dict__, "overlay_dir": None})
    )
    assert result.termination_reason == "claude_worker_requires_overlay"


def test_copying_the_whole_workspace_is_refused(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir(parents=True, exist_ok=True)
    worker = claude_worker.ClaudeCliWorker(
        _profile(),
        "research",
        claude_bin="/usr/bin/claude",
        popen_factory=lambda *a, **k: _FakeProcess(""),
        workspace_root=project,
    )
    result = worker.run(_spec(tmp_path))
    assert result.termination_reason == "workspace_root_copy_denied"


# ---- result handling -----------------------------------------------------


def test_successful_run_parses_the_result_envelope_and_usage(tmp_path: Path) -> None:
    worker, _ = _worker(tmp_path)
    result = worker.run(_spec(tmp_path))
    assert result.status == "completed"
    assert result.final_message == "add subtracts instead of adding"
    assert result.usage.input_tokens == 120
    assert result.usage.output_tokens == 45
    assert result.usage.cached_input_tokens == 10


def test_expired_auth_is_a_non_retryable_infrastructure_fault(tmp_path: Path) -> None:
    process = _FakeProcess(
        _envelope(
            "Failed to authenticate. API Error: 401 OAuth access token has expired.",
            is_error=True,
            status=401,
        ),
        returncode=1,
    )
    worker, _ = _worker(tmp_path, process=process)
    result = worker.run(_spec(tmp_path))
    # Retrying an expired token burns the whole cohort ladder and risks lockout.
    assert result.termination_reason == "claude_auth_failed"
    assert result.diagnostics["retryable"] is False
    assert result.diagnostics["infrastructure_fault"] == "claude_auth_failed"


def test_budget_exhaustion_is_classified_and_not_retried(tmp_path: Path) -> None:
    process = _FakeProcess(
        _envelope("Session budget exceeded", is_error=True), returncode=1
    )
    worker, _ = _worker(tmp_path, process=process)
    result = worker.run(_spec(tmp_path))
    assert result.termination_reason == "claude_budget_exhausted"
    assert result.diagnostics["retryable"] is False


def test_rate_limit_is_classified(tmp_path: Path) -> None:
    process = _FakeProcess(
        _envelope("rate limit reached", is_error=True, status=429), returncode=1
    )
    worker, _ = _worker(tmp_path, process=process)
    assert worker.run(_spec(tmp_path)).termination_reason == "claude_rate_limited"


def test_unparseable_output_fails_without_inventing_a_result(tmp_path: Path) -> None:
    worker, _ = _worker(tmp_path, process=_FakeProcess("total nonsense"))
    result = worker.run(_spec(tmp_path))
    assert result.status == "failed"
    assert result.termination_reason == "unparseable_worker_result"
    assert result.structured_output is None


def test_parse_diagnostics_describe_a_valid_wrapped_result(tmp_path: Path) -> None:
    worker, _ = _worker(tmp_path)
    result = worker.run(_spec(tmp_path))

    assert result.diagnostics["parse"] == {
        "stdout_chars": len(_envelope(RESULT_ENVELOPE)),
        "wrapper_json": "object",
        "wrapper_result": "string",
        "result_chars": len(RESULT_ENVELOPE),
        "result_marker_begin": True,
        "result_marker_end": True,
        "result_markers_ordered": True,
        "result_schema": "valid",
    }


def test_parse_diagnostics_identify_a_missing_result_end_marker(tmp_path: Path) -> None:
    truncated = RESULT_ENVELOPE.removesuffix("OJW_RESULT_END")
    worker, _ = _worker(tmp_path, process=_FakeProcess(_envelope(truncated)))
    result = worker.run(_spec(tmp_path))

    assert result.termination_reason == "unparseable_worker_result"
    assert result.diagnostics["parse"]["wrapper_json"] == "object"
    assert result.diagnostics["parse"]["result_marker_begin"] is True
    assert result.diagnostics["parse"]["result_marker_end"] is False
    assert result.diagnostics["parse"]["result_schema"] == "not_parsed"


def test_parse_diagnostics_identify_a_malformed_cli_wrapper(tmp_path: Path) -> None:
    worker, _ = _worker(tmp_path, process=_FakeProcess('{"type":'))
    result = worker.run(_spec(tmp_path))

    assert result.termination_reason == "unparseable_worker_result"
    assert result.diagnostics["parse"]["wrapper_json"] == "invalid"
    assert result.diagnostics["parse"]["result_marker_begin"] is False
    assert result.diagnostics["parse"]["result_marker_end"] is False
    assert result.diagnostics["parse"]["result_schema"] == "not_parsed"


def test_parse_diagnostics_do_not_retain_raw_stdout(tmp_path: Path) -> None:
    marker = "unique-raw-output-marker-that-must-not-persist"
    worker, _ = _worker(tmp_path, process=_FakeProcess(_envelope(f"OJW_RESULT_BEGIN\\n{marker}")))
    result = worker.run(_spec(tmp_path))

    assert marker not in json.dumps(result.diagnostics)


def test_timeout_is_reported_as_a_timeout(tmp_path: Path) -> None:
    class _HangingProcess(_FakeProcess):
        def __init__(self) -> None:
            super().__init__("")
            self._calls = 0

        def communicate(self, input: str | None = None, timeout: float | None = None):
            self._calls += 1
            if self._calls == 1:
                raise subprocess.TimeoutExpired(cmd="claude", timeout=timeout or 1)
            return "", ""

    worker, _ = _worker(tmp_path, process=_HangingProcess())
    result = worker.run(_spec(tmp_path))
    assert result.status == "timeout"
    assert result.termination_reason == "worker_timeout"


def test_a_failing_result_never_reports_completed(tmp_path: Path) -> None:
    blocked = RESULT_ENVELOPE.replace('"status":"completed"', '"status":"blocked"')
    worker, _ = _worker(tmp_path, process=_FakeProcess(_envelope(blocked)))
    result = worker.run(_spec(tmp_path))
    assert result.status == "blocked"
    assert result.error == "blocked"
