from __future__ import annotations

import importlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

codex_worker = importlib.import_module("codex_worker")


ROOT = Path(__file__).resolve().parents[1]
RESULT_SCHEMA = ROOT / "config" / "schemas" / "worker-result.schema.json"


def _spec(tmp_path: Path, **overrides: object) -> codex_worker.WorkerSpec:
    values: dict[str, object] = {
        "task_id": "task-001",
        "route_id": "route-001",
        "prompt": "Inspect the supplied evidence and return the required JSON.",
        "cwd": tmp_path,
        "model": "model-balanced",
        "effort": "medium",
        "sandbox": "read-only",
        "output_schema": RESULT_SCHEMA,
        "timeout_seconds": 120,
        "max_tokens": 12_000,
    }
    values.update(overrides)
    return codex_worker.WorkerSpec(**values)


def test_build_command_is_explicit_ephemeral_and_reads_prompt_from_stdin(tmp_path: Path) -> None:
    worker = codex_worker.CodexWorker(codex_bin="codex")
    command = worker.build_command(_spec(tmp_path))

    assert command[:2] == ["codex", "exec"]
    assert "--ignore-user-config" in command
    assert "--disable" in command
    assert command[command.index("--disable") + 1] == "hooks"
    assert "--ignore-rules" in command
    assert "--ephemeral" in command
    assert command[command.index("-C") + 1] == str(tmp_path.resolve())
    assert command[command.index("-m") + 1] == "model-balanced"
    assert 'model_reasoning_effort="medium"' in command
    assert 'approval_policy="never"' in command
    assert command[command.index("--sandbox") + 1] == "read-only"
    assert "features.multi_agent=false" in command
    assert not any("rollout_budget" in item for item in command)
    assert command[command.index("--output-schema") + 1] == str(RESULT_SCHEMA.resolve())
    assert command[-1] == "-"
    assert _spec(tmp_path).prompt not in command


def test_danger_full_access_is_never_available_to_headless_workers(tmp_path: Path) -> None:
    worker = codex_worker.CodexWorker()

    with pytest.raises(ValueError, match="sandbox"):
        worker.build_command(_spec(tmp_path, sandbox="danger-full-access"))


def test_ultra_never_enables_recursive_multi_agent_mode(tmp_path: Path) -> None:
    worker = codex_worker.CodexWorker()

    unvalidated = worker.build_command(_spec(tmp_path, effort="ultra"))
    validated = worker.build_command(
        _spec(tmp_path, effort="ultra", validated_ultra=True)
    )

    assert "features.multi_agent=false" in unvalidated
    assert "features.multi_agent=false" in validated
    assert "features.multi_agent=true" not in unvalidated
    assert "features.multi_agent=true" not in validated


def test_sanitize_environment_keeps_runtime_basics_and_drops_secrets() -> None:
    source = {
        "PATH": "/usr/bin",
        "HOME": "/Users/test",
        "LANG": "en_GB.UTF-8",
        "OPENAI_API_KEY": "secret",
        "CODEX_API_KEY": "secret",
        "AWS_SESSION_TOKEN": "secret",
        "SSH_AUTH_SOCK": "/tmp/agent.sock",
        "UNRELATED": "drop-me",
    }

    clean = codex_worker.sanitize_environment(source)

    assert clean["PATH"] == "/usr/bin"
    assert clean["HOME"] == "/Users/test"
    assert clean["OJW_CHILD"] == "1"
    assert "OPENAI_API_KEY" not in clean
    assert "CODEX_API_KEY" not in clean
    assert "AWS_SESSION_TOKEN" not in clean
    assert "SSH_AUTH_SOCK" not in clean
    assert "UNRELATED" not in clean


def test_parse_jsonl_extracts_thread_usage_and_last_structured_message() -> None:
    structured = {"status": "completed", "summary": "done"}
    stream = "\n".join(
        [
            json.dumps({"type": "thread.started", "thread_id": "thread-123"}),
            "not-json",
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {"type": "agent_message", "text": json.dumps(structured)},
                }
            ),
            json.dumps(
                {
                    "type": "turn.completed",
                    "usage": {
                        "input_tokens": 100,
                        "cached_input_tokens": 40,
                        "output_tokens": 25,
                        "reasoning_output_tokens": 9,
                    },
                }
            ),
        ]
    )

    parsed = codex_worker.parse_jsonl(stream)

    assert parsed.thread_id == "thread-123"
    assert parsed.usage.total_tokens == 125
    assert parsed.usage.reasoning_output_tokens == 9
    assert parsed.final_message == json.dumps(structured)
    assert parsed.structured_output == structured


class _CompletedProcess:
    def __init__(self, stdout: str, stderr: str = "", returncode: int = 0) -> None:
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode
        self.pid = 999_999
        self.communicated_input: str | None = None
        self.communicated_timeout: float | None = None

    def communicate(self, input: str | None = None, timeout: float | None = None):
        self.communicated_input = input
        self.communicated_timeout = timeout
        return self.stdout, self.stderr


def test_run_uses_argument_array_sanitized_environment_and_no_shell(tmp_path: Path) -> None:
    stdout = "\n".join(
        [
            json.dumps({"type": "thread.started", "thread_id": "thread-123"}),
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {"type": "agent_message", "text": '{"status":"completed"}'},
                }
            ),
            json.dumps(
                {
                    "type": "turn.completed",
                    "usage": {"input_tokens": 10, "output_tokens": 5},
                }
            ),
        ]
    )
    process = _CompletedProcess(stdout)
    captured: dict[str, object] = {}

    def fake_popen(command: list[str], **kwargs: object) -> _CompletedProcess:
        captured["command"] = command
        captured["kwargs"] = kwargs
        return process

    worker = codex_worker.CodexWorker(
        popen_factory=fake_popen,
        base_environment={"PATH": "/usr/bin", "OPENAI_API_KEY": "secret"},
    )
    spec = _spec(tmp_path)

    result = worker.run(spec)

    kwargs = captured["kwargs"]
    assert isinstance(kwargs, dict)
    assert kwargs.get("shell", False) is False
    assert kwargs["env"] == {"PATH": "/usr/bin", "OJW_CHILD": "1"}
    assert process.communicated_input == spec.prompt
    assert process.communicated_timeout == spec.timeout_seconds
    assert result.status == "completed"
    assert result.thread_id == "thread-123"
    assert result.usage.total_tokens == 15


def test_run_marks_usage_over_budget_as_token_limit(tmp_path: Path) -> None:
    stdout = json.dumps(
        {
            "type": "turn.completed",
            "usage": {"input_tokens": 900, "output_tokens": 200},
        }
    )
    process = _CompletedProcess(stdout)
    worker = codex_worker.CodexWorker(popen_factory=lambda *_args, **_kwargs: process)

    result = worker.run(_spec(tmp_path, max_tokens=1_000))

    assert result.status == "token_limit"
    assert result.termination_reason == "token_budget_exceeded"


class _TimeoutProcess(_CompletedProcess):
    def __init__(self) -> None:
        super().__init__("")
        self.calls = 0

    def communicate(self, input: str | None = None, timeout: float | None = None):
        self.calls += 1
        if self.calls == 1:
            raise subprocess.TimeoutExpired(cmd=["codex"], timeout=timeout or 0)
        return "", ""


def test_run_terminates_and_reports_timeout(tmp_path: Path) -> None:
    process = _TimeoutProcess()
    terminated: list[int] = []
    worker = codex_worker.CodexWorker(
        popen_factory=lambda *_args, **_kwargs: process,
        process_group_terminator=lambda proc: terminated.append(proc.pid),
    )

    result = worker.run(_spec(tmp_path, timeout_seconds=30))

    assert terminated == [process.pid]
    assert result.status == "timeout"
    assert result.termination_reason == "time_limit"


def test_worker_result_serializes_diagnostics_but_not_private_recovery_context() -> None:
    result = codex_worker.WorkerResult(
        task_id="task-001",
        route_id="route-001",
        status="timeout",
        termination_reason="post_tool_completion_timeout",
        started_at=1.0,
        finished_at=2.0,
        command=("codex", "app-server"),
        diagnostics={"tool_calls_completed": 1},
        recovery_context=({"response": "bounded private handoff"},),
    )

    serialized = result.to_dict()

    assert serialized["diagnostics"] == {"tool_calls_completed": 1}
    assert "recovery_context" not in serialized


def test_runtime_schemas_are_provider_neutral() -> None:
    schema_dir = ROOT / "config" / "schemas"
    for name in (
        "route.schema.json",
        "worker-result.schema.json",
        "verifier-result.schema.json",
    ):
        data = json.loads((schema_dir / name).read_text())
        serialized = json.dumps(data).lower()
        assert "gpt-" not in serialized
        assert "claude" not in serialized
        assert data["additionalProperties"] is False

    route = json.loads((schema_dir / "route.schema.json").read_text())
    assert route["properties"]["task_kind"]["enum"] == [
        "direct_reply",
        "research",
        "small_fix",
        "implementation",
        "architecture",
        "debugging",
        "security",
        "parallel",
    ]
    assert route["properties"]["parallelism"] == {
        "type": "integer",
        "minimum": 1,
        "maximum": 4,
    }
    assert route["properties"]["permission_scope"]["enum"] == [
        "read_only",
        "workspace_write",
    ]
    assert route["properties"]["future_gate"]["enum"] == [
        "none",
        "parent_controller",
    ]

    worker_result = json.loads((schema_dir / "worker-result.schema.json").read_text())
    assert set(worker_result["required"]) == {
        "status",
        "summary",
        "changed_files",
        "tests",
        "evidence",
        "needs_user",
    }
    assert worker_result["properties"]["remaining_risk"]["description"].startswith(
        "Legacy compatibility only"
    )

    verifier_result = json.loads(
        (schema_dir / "verifier-result.schema.json").read_text()
    )
    assert verifier_result["properties"]["verdict"]["enum"] == [
        "pass",
        "fail",
        "blocked",
    ]
    assert set(verifier_result["required"]) == {
        "verdict",
        "feedback",
        "evidence",
    }
    assert verifier_result["properties"]["remaining_risk"]["description"].startswith(
        "Legacy compatibility only"
    )
