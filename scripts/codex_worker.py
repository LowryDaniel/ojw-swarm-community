#!/usr/bin/env python3
"""Run one bounded Codex worker with explicit routing and a sanitized environment."""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

try:
    from .redaction import redact_text
except ImportError:
    from redaction import redact_text

ALLOWED_SANDBOXES = frozenset({"read-only", "workspace-write"})
ALLOWED_ENVIRONMENT_KEYS = frozenset(
    {
        "COLORTERM",
        "CURL_CA_BUNDLE",
        "HOME",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "LOGNAME",
        "NO_COLOR",
        "PATH",
        "REQUESTS_CA_BUNDLE",
        "SHELL",
        "SSL_CERT_DIR",
        "SSL_CERT_FILE",
        "TERM",
        "TMPDIR",
        "USER",
    }
)
SENSITIVE_ENVIRONMENT_NAME = re.compile(
    r"(?:AUTH|COOKIE|CREDENTIAL|KEY|PASS(?:WORD|WD)?|SECRET|SESSION|TOKEN)", re.I
)
SAFE_ROUTE_VALUE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:+-]*$")
MIN_TIMEOUT_SECONDS = 5
MAX_TIMEOUT_SECONDS = 7_200
MIN_TOKEN_BUDGET = 1_000
MAX_TOKEN_BUDGET = 500_000


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0
    reasoning_output_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    def to_dict(self) -> dict[str, int]:
        return {
            "input_tokens": self.input_tokens,
            "cached_input_tokens": self.cached_input_tokens,
            "output_tokens": self.output_tokens,
            "reasoning_output_tokens": self.reasoning_output_tokens,
            "total_tokens": self.total_tokens,
        }


@dataclass(frozen=True)
class ParsedJSONL:
    thread_id: str | None = None
    final_message: str | None = None
    structured_output: Any = None
    usage: Usage = field(default_factory=Usage)
    turn_error: str | None = None


@dataclass(frozen=True)
class WorkerSpec:
    task_id: str
    route_id: str
    prompt: str
    cwd: Path
    model: str
    effort: str
    sandbox: str = "read-only"
    output_schema: Path | None = None
    timeout_seconds: int = 900
    max_tokens: int = 50_000
    validated_ultra: bool = False
    extra_environment: Mapping[str, str] = field(default_factory=dict)
    role: str = "worker"
    project_root: Path | None = None
    overlay_dir: Path | None = None
    dynamic_tools_enabled: bool = True
    loop_mode: str = "single_action"
    routing_role: str | None = None
    routing_task_kind: str | None = None


@dataclass(frozen=True)
class WorkerResult:
    task_id: str
    route_id: str
    status: str
    termination_reason: str
    started_at: float
    finished_at: float
    command: tuple[str, ...]
    thread_id: str | None = None
    final_message: str | None = None
    structured_output: Any = None
    usage: Usage = field(default_factory=Usage)
    return_code: int | None = None
    error: str | None = None
    diagnostics: dict[str, Any] = field(default_factory=dict)
    recovery_context: tuple[dict[str, Any], ...] = field(default_factory=tuple, repr=False)

    @property
    def duration_seconds(self) -> float:
        return max(0.0, self.finished_at - self.started_at)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": "1.0",
            "task_id": self.task_id,
            "route_id": self.route_id,
            "status": self.status,
            "termination_reason": self.termination_reason,
            "duration_seconds": self.duration_seconds,
            "thread_id": self.thread_id,
            "final_message": self.final_message,
            "structured_output": self.structured_output,
            "usage": self.usage.to_dict(),
            "return_code": self.return_code,
            "error": self.error,
            "diagnostics": self.diagnostics,
        }


def sanitize_environment(
    source: Mapping[str, str], extra: Mapping[str, str] | None = None
) -> dict[str, str]:
    """Return the minimum environment needed by a local Codex subprocess."""
    clean: dict[str, str] = {}
    for values in (source, extra or {}):
        for key, value in values.items():
            if key not in ALLOWED_ENVIRONMENT_KEYS:
                continue
            if SENSITIVE_ENVIRONMENT_NAME.search(key):
                continue
            clean[key] = str(value)
    clean["OJW_CHILD"] = "1"
    return clean


def _non_negative_int(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def parse_jsonl(stream: str) -> ParsedJSONL:
    """Extract stable worker fields from a Codex ``--json`` event stream."""
    thread_id: str | None = None
    final_message: str | None = None
    structured_output: Any = None
    usage = Usage()
    turn_error: str | None = None

    for raw_line in stream.splitlines():
        try:
            event = json.loads(raw_line)
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(event, dict):
            continue
        event_type = event.get("type")
        if event_type == "thread.started" and isinstance(event.get("thread_id"), str):
            thread_id = event["thread_id"]
        elif event_type == "item.completed":
            item = event.get("item")
            if isinstance(item, dict) and item.get("type") == "agent_message":
                text = item.get("text")
                if isinstance(text, str):
                    final_message = text
                    try:
                        structured_output = json.loads(text)
                    except json.JSONDecodeError:
                        structured_output = None
        elif event_type == "turn.completed":
            raw_usage = event.get("usage")
            if isinstance(raw_usage, dict):
                usage = Usage(
                    input_tokens=_non_negative_int(raw_usage.get("input_tokens")),
                    cached_input_tokens=_non_negative_int(
                        raw_usage.get("cached_input_tokens")
                    ),
                    output_tokens=_non_negative_int(raw_usage.get("output_tokens")),
                    reasoning_output_tokens=_non_negative_int(
                        raw_usage.get("reasoning_output_tokens")
                    ),
                )
        elif event_type in {"turn.failed", "error"}:
            candidate = event.get("error") or event.get("message")
            if isinstance(candidate, dict):
                candidate = candidate.get("message")
            if isinstance(candidate, str):
                turn_error = candidate

    return ParsedJSONL(
        thread_id=thread_id,
        final_message=final_message,
        structured_output=structured_output,
        usage=usage,
        turn_error=turn_error,
    )


def _redact_runtime_text(value: str, limit: int = 2_000) -> str:
    return redact_text(value[-limit:], limit)


def _terminate_process_group(process: subprocess.Popen[str]) -> None:
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except (AttributeError, ProcessLookupError, PermissionError):
        process.kill()


class CodexWorker:
    """Construct and run one non-shell Codex child process."""

    def __init__(
        self,
        *,
        codex_bin: str = "codex",
        popen_factory: Callable[..., subprocess.Popen[str]] = subprocess.Popen,
        base_environment: Mapping[str, str] | None = None,
        process_group_terminator: Callable[[subprocess.Popen[str]], None] = (
            _terminate_process_group
        ),
    ) -> None:
        self.codex_bin = codex_bin
        self._popen_factory = popen_factory
        self._base_environment = dict(base_environment or os.environ)
        self._process_group_terminator = process_group_terminator

    def build_command(self, spec: WorkerSpec) -> list[str]:
        cwd, output_schema = self._validate_spec(spec)
        # Every subordinate OJW role is headless. Ultra controls reasoning only;
        # it must never silently enable recursive native-agent orchestration.
        multi_agent = False
        command = [
            self.codex_bin,
            "exec",
            "--ignore-user-config",
            "--disable",
            "hooks",
            "--ignore-rules",
            "--ephemeral",
            "--skip-git-repo-check",
            "-C",
            str(cwd),
            "-m",
            spec.model,
            "-c",
            f'model_reasoning_effort="{spec.effort}"',
            "-c",
            'approval_policy="never"',
            "-c",
            f"features.multi_agent={'true' if multi_agent else 'false'}",
            "--sandbox",
            spec.sandbox,
            "--json",
        ]
        if output_schema is not None:
            command.extend(("--output-schema", str(output_schema)))
        command.append("-")
        return command

    def run(self, spec: WorkerSpec) -> WorkerResult:
        command = self.build_command(spec)
        cwd = Path(spec.cwd).resolve()
        environment = sanitize_environment(
            self._base_environment, spec.extra_environment
        )
        started_at = time.time()
        process = self._popen_factory(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=str(cwd),
            env=environment,
            shell=False,
            start_new_session=True,
        )
        try:
            stdout, stderr = process.communicate(
                input=spec.prompt, timeout=spec.timeout_seconds
            )
        except subprocess.TimeoutExpired:
            self._process_group_terminator(process)
            try:
                stdout, stderr = process.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                stdout, stderr = process.communicate()
            finished_at = time.time()
            return WorkerResult(
                task_id=spec.task_id,
                route_id=spec.route_id,
                status="timeout",
                termination_reason="time_limit",
                started_at=started_at,
                finished_at=finished_at,
                command=tuple(command),
                return_code=process.returncode,
                error=_redact_runtime_text(stderr or "worker exceeded time limit"),
            )

        finished_at = time.time()
        parsed = parse_jsonl(stdout)
        if parsed.usage.total_tokens > spec.max_tokens:
            status = "token_limit"
            termination_reason = "token_budget_exceeded"
        elif process.returncode != 0 or parsed.turn_error:
            status = "failed"
            termination_reason = "worker_error"
        else:
            status = "completed"
            termination_reason = "success"

        error_text = parsed.turn_error or stderr
        return WorkerResult(
            task_id=spec.task_id,
            route_id=spec.route_id,
            status=status,
            termination_reason=termination_reason,
            started_at=started_at,
            finished_at=finished_at,
            command=tuple(command),
            thread_id=parsed.thread_id,
            final_message=parsed.final_message,
            structured_output=parsed.structured_output,
            usage=parsed.usage,
            return_code=process.returncode,
            error=_redact_runtime_text(error_text) if error_text else None,
        )

    @staticmethod
    def _validate_spec(spec: WorkerSpec) -> tuple[Path, Path | None]:
        if not spec.task_id.strip() or not spec.route_id.strip():
            raise ValueError("task_id and route_id are required")
        if not spec.prompt.strip():
            raise ValueError("prompt must not be empty")
        for label, value in (("model", spec.model), ("effort", spec.effort)):
            if not SAFE_ROUTE_VALUE.fullmatch(value):
                raise ValueError(f"invalid {label}: {value!r}")
        if spec.sandbox not in ALLOWED_SANDBOXES:
            raise ValueError(f"unsupported sandbox: {spec.sandbox}")
        if spec.validated_ultra and spec.effort != "ultra":
            raise ValueError("validated_ultra is only valid with effort=ultra")
        if not MIN_TIMEOUT_SECONDS <= spec.timeout_seconds <= MAX_TIMEOUT_SECONDS:
            raise ValueError(
                f"timeout_seconds must be between {MIN_TIMEOUT_SECONDS} and "
                f"{MAX_TIMEOUT_SECONDS}"
            )
        if not MIN_TOKEN_BUDGET <= spec.max_tokens <= MAX_TOKEN_BUDGET:
            raise ValueError(
                f"max_tokens must be between {MIN_TOKEN_BUDGET} and "
                f"{MAX_TOKEN_BUDGET}"
            )
        cwd = Path(spec.cwd).expanduser().resolve()
        if not cwd.is_dir():
            raise ValueError(f"cwd is not a directory: {cwd}")
        output_schema: Path | None = None
        if spec.output_schema is not None:
            output_schema = Path(spec.output_schema).expanduser().resolve()
            if not output_schema.is_file():
                raise ValueError(f"output_schema is not a file: {output_schema}")
            try:
                json.loads(output_schema.read_text())
            except (OSError, json.JSONDecodeError) as exc:
                raise ValueError(f"output_schema is not valid JSON: {output_schema}") from exc
        return cwd, output_schema
