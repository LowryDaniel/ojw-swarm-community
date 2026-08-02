"""Shared provider-tagged coordination log for one OJW task."""

from __future__ import annotations

import fcntl
import json
import os
import re
import stat
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

try:
    from .provider_gateway import ProviderRegistry
except ImportError:  # direct script execution
    from provider_gateway import ProviderRegistry

SAFE_VALUE = re.compile(r"^[A-Za-z0-9._:/+-]{0,160}$")
SAFE_MODEL_VALUE = re.compile(r"^(?:-|[A-Za-z0-9][A-Za-z0-9 ._:/+()\-]{0,159})$")
ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PROVIDER_REGISTRY_PATH = ROOT / "config" / "providers.json"
STATUSES = {
    "queued",
    "running",
    "passed",
    "failed",
    "blocked",
    "proposal_ready",
    "returned_to_parent",
    "completed",
    "awaiting_orchestrator",
    "replan_required",
    "orchestrator_fallback_required",
    "quota_suspended",
    "cancelled",
}
TERMINATIONS = {
    "none",
    "success",
    "verifier_failed",
    "parent_controller",
    "quota",
    "budget",
    "timeout",
    "external_blocker",
    "semantic_exhaustion",
    "orchestrator_fallback",
    "user_cancelled",
}


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass(frozen=True)
class CoordinationEvent:
    provider: str
    role: str
    status: str
    model: str = "-"
    effort: str = "-"
    evidence: str = "-"
    termination: str = "none"
    quota_reset_at: str = "-"
    timestamp: str = ""


def active_controller() -> str:
    """Return the enabled controller seat from the trust-tier registry."""
    try:
        return ProviderRegistry(DEFAULT_PROVIDER_REGISTRY_PATH).controller
    except (OSError, ValueError):
        # The log may still be initialized to preserve failure evidence, but an
        # event cannot be accepted until a valid registry authorizes its seat.
        return "-"


class CoordinationLog:
    def __init__(
        self,
        task_dir: Path,
        task_id: str,
        *,
        registry_path: Path = DEFAULT_PROVIDER_REGISTRY_PATH,
    ) -> None:
        self.task_dir = task_dir.resolve()
        self.task_id = task_id
        self.registry_path = registry_path.resolve()
        self.markdown_path = self.task_dir / "COORDINATION.md"
        self.jsonl_path = self.task_dir / "coordination.jsonl"
        self.lock_path = self.task_dir / ".coordination.lock"

    def initialize(self, *, prompt_hash: str, controller: str | None = None) -> None:
        # Default to the seat named in config/providers.json rather than a
        # hardcoded "codex", so the coordination log records who actually ran.
        controller = controller or active_controller()
        self.task_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.markdown_path.is_symlink() or (
            self.markdown_path.exists() and not self.markdown_path.is_file()
        ):
            raise RuntimeError("unsafe coordination log")
        if self.markdown_path.exists():
            return
        content = (
            f"# OJW Coordination — {self.task_id}\n\n"
            f"- Controller: `{controller}`\n"
            f"- Prompt hash: `{prompt_hash}`\n"
            "- Raw prompts, credentials, and tool output are deliberately excluded.\n\n"
            "| Timestamp | Provider | Role | Model | Effort | Status | Evidence | Termination | Quota reset |\n"
            "|---|---|---|---|---|---|---|---|---|\n"
        )
        fd = os.open(self.markdown_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())

    @staticmethod
    def _open_append(path: Path, *, create: bool) -> int:
        flags = os.O_APPEND | os.O_WRONLY
        if create:
            flags |= os.O_CREAT
        if not hasattr(os, "O_NOFOLLOW"):
            raise RuntimeError("symlink-safe coordination append unsupported")
        flags |= os.O_NOFOLLOW
        try:
            fd = os.open(path, flags, 0o600)
        except FileNotFoundError as exc:
            raise RuntimeError("coordination log not initialized") from exc
        except OSError as exc:
            raise RuntimeError("unsafe coordination log") from exc
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            raise RuntimeError("unsafe coordination log")
        return fd

    @staticmethod
    def _safe(value: str, field: str) -> str:
        pattern = SAFE_MODEL_VALUE if field == "model" else SAFE_VALUE
        if not pattern.fullmatch(value):
            raise ValueError(f"unsafe coordination {field}")
        return value or "-"

    def _validated(self, event: CoordinationEvent) -> CoordinationEvent:
        try:
            registry = ProviderRegistry(self.registry_path)
        except (OSError, ValueError) as exc:
            raise ValueError("invalid provider registry") from exc
        if event.provider not in registry.provider_names(include_disabled=True):
            raise ValueError("unsupported provider")
        if event.role not in registry.roles or not registry.allows_role(
            event.provider, event.role, include_disabled=True
        ):
            raise ValueError("unsupported role")
        if event.status not in STATUSES:
            raise ValueError("unsupported status")
        if event.termination not in TERMINATIONS:
            raise ValueError("unsupported termination")
        return CoordinationEvent(
            provider=event.provider,
            role=event.role,
            status=event.status,
            model=self._safe(event.model, "model"),
            effort=self._safe(event.effort, "effort"),
            evidence=self._safe(event.evidence, "evidence"),
            termination=event.termination,
            quota_reset_at=self._safe(event.quota_reset_at, "quota_reset_at"),
            timestamp=event.timestamp or _timestamp(),
        )

    def append(self, event: CoordinationEvent) -> None:
        event = self._validated(event)
        self.task_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(self.lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        with os.fdopen(fd, "r+") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                markdown_fd = self._open_append(self.markdown_path, create=False)
                try:
                    json_fd = self._open_append(self.jsonl_path, create=True)
                except Exception:
                    os.close(markdown_fd)
                    raise
                with (
                    os.fdopen(markdown_fd, "a", encoding="utf-8") as markdown,
                    os.fdopen(json_fd, "a", encoding="utf-8") as jsonl,
                ):
                    markdown.write(
                        f"| {event.timestamp} | {event.provider} | {event.role} | {event.model} | "
                        f"{event.effort} | {event.status} | {event.evidence} | "
                        f"{event.termination} | {event.quota_reset_at} |\n"
                    )
                    markdown.flush()
                    os.fsync(markdown.fileno())
                    jsonl.write(json.dumps(asdict(event), sort_keys=True) + "\n")
                    jsonl.flush()
                    os.fsync(jsonl.fileno())
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
