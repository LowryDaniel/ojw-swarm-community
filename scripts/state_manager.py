"""
OJW Swarm — State Management

Handles task lifecycle: creation, stage transitions, handoff logging,
and manifest tracking. All state is file-based (JSON/MD) for human
readability and zero-infrastructure operation.

Usage:
    python state_manager.py create "Task title" --classification new_feature
    python state_manager.py status [task_id]
    python state_manager.py advance <task_id>
    python state_manager.py handoff <task_id> --from planner --to researcher --file handoff.json
    python state_manager.py fail <task_id> --reason "description"
    python state_manager.py complete <task_id>
    python state_manager.py log-learn <task_id> --file learning.json
    python state_manager.py list
"""

import argparse
import fcntl
import json
import os
import re
import sys
import tempfile
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import NoReturn

try:
    from .redaction import redact
except ImportError:
    from redaction import redact

STATE_DIR = Path(__file__).parent.parent / "state"
LOGS_DIR = Path(__file__).parent.parent / "logs"
TRAJECTORIES_LOG = LOGS_DIR / "trajectories.jsonl"

PIPELINES = {
    "simple_qa": [],
    "research": ["researcher"],
    "small_fix": ["implementer", "reviewer"],
    "new_feature": [
        "planner", "researcher", "architect",
        "implementer", "tester", "reviewer", "judge"
    ],
}

VALID_CLASSIFICATIONS = list(PIPELINES.keys())
TASK_ID_PATTERN = re.compile(r"task-[0-9]{3,}")
HANDOFF_REQUIRED_FIELDS = {
    "objective",
    "constraints",
    "inputs_used",
    "deliverable",
    "success_criteria",
}
RALF_STAGE_LIMITS = {
    "planner": 1,
    "researcher": 3,
    "architect": 3,
    "implementer": 3,
    "tester": 3,
    "reviewer": 2,
    "judge": 1,
}
_THREAD_LOCK = threading.RLock()


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _error(message: str) -> NoReturn:
    print(f"ERROR: {message}", file=sys.stderr)
    raise SystemExit(1)


def _validate_task_id(task_id: str) -> str:
    if not isinstance(task_id, str) or TASK_ID_PATTERN.fullmatch(task_id) is None:
        _error(f"Invalid task_id '{task_id}'. Expected task-NNN.")
    number = int(task_id.removeprefix("task-"))
    if number < 1 or task_id != f"task-{number:03d}":
        _error(f"Invalid task_id '{task_id}'. Expected canonical task-NNN form.")
    return task_id


def _task_dir(task_id: str) -> Path:
    task_id = _validate_task_id(task_id)
    root = STATE_DIR.resolve()
    candidate = STATE_DIR / task_id
    try:
        candidate.resolve().relative_to(root)
    except ValueError:
        _error(f"Task path for '{task_id}' escapes the state directory.")
    return candidate


@contextmanager
def _state_lock():
    """Serialize state mutations across threads and local processes."""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    lock_path = STATE_DIR / ".state.lock"
    with _THREAD_LOCK, lock_path.open("a+", encoding="utf-8") as handle:
        os.chmod(lock_path, 0o600)
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _atomic_write_json(path: Path, value) -> None:
    """Durably replace a JSON file without exposing partial or broad-mode state."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            os.fchmod(handle.fileno(), 0o600)
            json.dump(redact(value), handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        os.chmod(path, 0o600)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _append_jsonl(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.fchmod(descriptor, 0o600)
    except BaseException:
        os.close(descriptor)
        raise
    with os.fdopen(descriptor, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(redact(value), sort_keys=True) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def _next_task_id():
    """Generate the next sequential task ID while the global lock is held."""
    numbers = []
    for path in STATE_DIR.glob("task-*"):
        match = TASK_ID_PATTERN.fullmatch(path.name)
        if match is not None:
            numbers.append(int(path.name.removeprefix("task-")))
    next_number = max(numbers, default=0) + 1
    return f"task-{next_number:03d}"


def _load_manifest(task_id: str) -> dict:
    manifest_path = _task_dir(task_id) / "manifest.json"
    if not manifest_path.exists():
        _error(f"Task {task_id} not found.")
    try:
        with manifest_path.open(encoding="utf-8") as handle:
            manifest = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        _error(f"Task {task_id} manifest is unreadable: {exc}")
    if not isinstance(manifest, dict) or manifest.get("task_id") != task_id:
        _error(f"Task {task_id} manifest is invalid.")
    return manifest


def _save_manifest(task_id: str, manifest: dict):
    manifest_path = _task_dir(task_id) / "manifest.json"
    if manifest.get("task_id") != task_id:
        _error(f"Refusing to save manifest with mismatched task_id for {task_id}.")
    _atomic_write_json(manifest_path, manifest)


def _stage_gate_mode() -> str:
    mode = os.environ.get("OJW_STAGE_GATE", "deny").lower()
    if mode not in {"off", "warn", "deny"}:
        return "deny"
    return mode


def _load_handoff(path: Path) -> dict | None:
    try:
        with open(path) as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _validate_handoff(data: dict) -> None:
    missing = sorted(HANDOFF_REQUIRED_FIELDS - set(data))
    if missing:
        _error(f"Invalid handoff: missing required fields: {', '.join(missing)}.")
    for field in ("objective", "deliverable"):
        if not isinstance(data[field], str) or not data[field].strip():
            _error(f"Invalid handoff: '{field}' must be a non-empty string.")
    for field in ("constraints", "inputs_used", "success_criteria"):
        if not isinstance(data[field], list):
            _error(f"Invalid handoff: '{field}' must be an array.")
    if not data["success_criteria"]:
        _error("Invalid handoff: 'success_criteria' must not be empty.")
    if any(not isinstance(item, str) or not item.strip() for item in data["success_criteria"]):
        _error("Invalid handoff: every success criterion must be a non-empty string.")


def _handoff_exists(task_id: str, from_agent: str, to_agent: str) -> bool:
    handoff_dir = _task_dir(task_id) / "handoffs"
    if not handoff_dir.exists():
        return False
    for path in sorted(handoff_dir.glob("*.json")):
        data = _load_handoff(path)
        if not data:
            continue
        if data.get("from") == from_agent and data.get("to") == to_agent:
            return True
    return False


def _next_stage(manifest: dict) -> str | None:
    pipeline = manifest["pipeline"]
    current = manifest["current_stage"]
    if current not in pipeline:
        print(f"ERROR: Current stage '{current}' not in pipeline.", file=sys.stderr)
        sys.exit(1)
    current_idx = pipeline.index(current)
    if current_idx + 1 < len(pipeline):
        return pipeline[current_idx + 1]
    return None


def _check_advance_gate(task_id: str, *, emit: bool = True) -> bool:
    manifest = _load_manifest(task_id)
    if manifest["status"] != "in_progress":
        if emit:
            print(
                f"ERROR: Task {task_id} is '{manifest['status']}', cannot advance.",
                file=sys.stderr,
            )
        return False
    current = manifest["current_stage"]
    next_stage = _next_stage(manifest)
    if next_stage is None:
        return True
    if _handoff_exists(task_id, current, next_stage):
        return True

    message = (
        f"Missing handoff for {task_id}: expected JSON handoff from "
        f"'{current}' to '{next_stage}' before advance."
    )
    mode = _stage_gate_mode()
    if mode == "off":
        if emit:
            print(f"stage-gate off: {message}", file=sys.stderr)
        return True
    if mode == "warn":
        if emit:
            print(f"WARNING: {message}", file=sys.stderr)
        return True
    if emit:
        print(f"ERROR: {message}", file=sys.stderr)
    return False


def _collect_ralf_failures(task_id: str) -> list:
    """Enumerate RALF feedback entries for a task (Q4: misclassification signal)."""
    feedback_dir = STATE_DIR / task_id / "feedback"
    if not feedback_dir.exists():
        return []
    out = []
    for f in sorted(feedback_dir.glob("*.json")):
        try:
            with open(f) as fh:
                rec = json.load(fh)
        except (OSError, json.JSONDecodeError):
            continue
        out.append({
            "stage": rec.get("stage"),
            "iteration": rec.get("iteration"),
            "reason": rec.get("failure_reason"),
        })
    return out


def _derive_outcome_signal(manifest: dict) -> str:
    if manifest.get("status") != "completed":
        return "incomplete"
    return "clean" if manifest.get("total_iterations", 0) == 0 else "recovered"


def _write_trajectory(manifest: dict) -> None:
    """Append a terminal-state task record to logs/trajectories.jsonl.

    Idempotent via manifest['trajectory_logged']. Write failures degrade to a
    stderr warning rather than blocking task completion — the trajectory log
    is observational, not load-bearing for the pipeline.
    """
    if manifest.get("trajectory_logged"):
        return

    task_id = manifest["task_id"]
    created = manifest.get("created")
    terminated = manifest.get("completed_at") or manifest.get("blocked_at") or _now()

    duration_seconds = None
    try:
        if created and terminated:
            duration_seconds = int(
                (datetime.fromisoformat(terminated) - datetime.fromisoformat(created))
                .total_seconds()
            )
    except (TypeError, ValueError):
        duration_seconds = None

    record = {
        "task_id": task_id,
        "title": manifest.get("title"),
        "classification": manifest.get("classification"),
        "pipeline": manifest.get("pipeline", []),
        "completed_stages": manifest.get("completed_stages", []),
        "terminal_status": manifest.get("status"),
        "total_ralf_iterations": manifest.get("total_iterations", 0),
        "ralf_failures": _collect_ralf_failures(task_id),
        "total_api_calls": manifest.get("total_api_calls", 0),
        "tokens_used": manifest.get("tokens_used", 0),
        "created": created,
        "terminated": terminated,
        "duration_seconds": duration_seconds,
        "outcome_signal": _derive_outcome_signal(manifest),
        "source_project": manifest.get("source_project"),
        "source_project_name": manifest.get("source_project_name"),
        "parent_task_id": manifest.get("parent_task_id"),
        "child_task_ids": manifest.get("child_task_ids", []),
    }

    try:
        _append_jsonl(TRAJECTORIES_LOG, record)
    except OSError as e:
        print(f"WARNING: trajectory write failed: {e}", file=sys.stderr)
        return

    manifest["trajectory_logged"] = True
    _save_manifest(task_id, manifest)


def create_task(title: str, classification: str,
                source_project: str = None,
                parent: str = None) -> str:
    """Create a new task with manifest and directory structure.

    `source_project` captures where the dispatch came from so the trajectory
    log spans all calling projects, not just OJW Swarm itself. Defaults to
    the absolute cwd at invocation time, which is correct when the dispatch
    skill calls this without cd'ing into the swarm directory.

    `parent` is an optional parent task ID for decomposed sub-tasks. When
    set, the new task is registered in the parent's `child_task_ids` list.
    No constraint on parent's classification or status — decomposition
    decisions are the Orchestrator's judgement, not the script's.
    """
    if classification not in VALID_CLASSIFICATIONS:
        print(f"ERROR: Invalid classification '{classification}'. "
              f"Must be one of: {VALID_CLASSIFICATIONS}", file=sys.stderr)
        sys.exit(1)

    if source_project is None:
        source_project = os.getcwd()
    source_project = str(Path(source_project).resolve())

    pipeline = PIPELINES[classification]
    with _state_lock():
        parent_manifest = _load_manifest(parent) if parent else None
        task_id = _next_task_id()
        task_dir = _task_dir(task_id)

        task_dir.mkdir(parents=True, exist_ok=False)
        (task_dir / "handoffs").mkdir()
        (task_dir / "artifacts").mkdir()
        (task_dir / "feedback").mkdir()

        manifest = {
            "task_id": task_id,
            "title": redact(title),
            "created": _now(),
            "status": "in_progress" if pipeline else "completed",
            "current_stage": pipeline[0] if pipeline else None,
            "classification": classification,
            "pipeline": pipeline,
            "completed_stages": [],
            "total_iterations": 0,
            "stage_iterations": {},
            "total_api_calls": 0,
            "token_budget": 500000,
            "tokens_used": 0,
            "source_project": source_project,
            "source_project_name": Path(source_project).name,
            "parent_task_id": parent,
            "child_task_ids": [],
        }

        _save_manifest(task_id, manifest)

        if parent_manifest is not None:
            parent_manifest.setdefault("child_task_ids", [])
            parent_manifest["child_task_ids"].append(task_id)
            _save_manifest(parent, parent_manifest)

    print(json.dumps({
        "task_id": task_id,
        "status": manifest["status"],
        "classification": classification,
        "pipeline": pipeline,
        "current_stage": manifest["current_stage"],
        "path": str(task_dir),
        "source_project": source_project,
        "parent_task_id": parent,
    }, indent=2))

    return task_id


def get_status(task_id: str = None):
    """Show status of a specific task or all tasks."""
    if task_id:
        with _state_lock():
            manifest = _load_manifest(task_id)
        print(json.dumps(manifest, indent=2))
    else:
        with _state_lock():
            tasks = []
            for task_dir in sorted(STATE_DIR.glob("task-*")):
                if TASK_ID_PATTERN.fullmatch(task_dir.name) is None:
                    continue
                manifest_path = task_dir / "manifest.json"
                if manifest_path.exists():
                    m = _load_manifest(task_dir.name)
                    tasks.append({
                        "task_id": m["task_id"],
                        "title": m["title"],
                        "status": m["status"],
                        "current_stage": m.get("current_stage"),
                        "classification": m["classification"],
                    })
        if tasks:
            print(json.dumps(tasks, indent=2))
        else:
            print("No tasks found.")


def advance_task(task_id: str):
    """Move task to the next pipeline stage."""
    with _state_lock():
        manifest = _load_manifest(task_id)

        if manifest["status"] != "in_progress":
            _error(f"Task {task_id} is '{manifest['status']}', cannot advance.")

        pipeline = manifest["pipeline"]
        current = manifest["current_stage"]

        if current not in pipeline:
            _error(f"Current stage '{current}' not in pipeline.")

        current_idx = pipeline.index(current)
        if manifest.get("completed_stages", []) != pipeline[:current_idx]:
            _error(f"Task {task_id} completed-stage history does not match its pipeline.")
        if current_idx + 1 < len(pipeline) and not _check_advance_gate(task_id):
            raise SystemExit(1)

        manifest["completed_stages"].append(current)

        if current_idx + 1 < len(pipeline):
            next_stage = pipeline[current_idx + 1]
            manifest["current_stage"] = next_stage
            manifest["status"] = "in_progress"
            _save_manifest(task_id, manifest)
            output = {
                "task_id": task_id,
                "advanced_from": current,
                "advanced_to": next_stage,
                "remaining": pipeline[current_idx + 2:],
            }
        else:
            manifest["current_stage"] = None
            manifest["status"] = "completed"
            manifest["completed_at"] = _now()
            _save_manifest(task_id, manifest)
            _write_trajectory(manifest)
            output = {
                "task_id": task_id,
                "advanced_from": current,
                "status": "completed",
                "message": "All pipeline stages complete. Task delivered.",
            }
    print(json.dumps(output, indent=2))


def record_handoff(task_id: str, from_agent: str, to_agent: str, handoff_file: str):
    """Record a handoff between agents."""
    try:
        with Path(handoff_file).open(encoding="utf-8") as handle:
            handoff_data = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        _error(f"Handoff file is unreadable: {exc}")
    if not isinstance(handoff_data, dict):
        _error("Invalid handoff: top-level JSON value must be an object.")
    _validate_handoff(handoff_data)

    with _state_lock():
        manifest = _load_manifest(task_id)
        if manifest.get("status") != "in_progress":
            _error(f"Task {task_id} is '{manifest.get('status')}', cannot record a handoff.")
        current = manifest.get("current_stage")
        expected_to = _next_stage(manifest)
        current_index = manifest["pipeline"].index(current)
        if manifest.get("completed_stages", []) != manifest["pipeline"][:current_index]:
            _error(f"Task {task_id} completed-stage history does not match its pipeline.")
        if from_agent != current:
            _error(
                f"Invalid handoff for {task_id}: expected from '{current}', got '{from_agent}'."
            )
        if expected_to is None:
            _error(f"Task {task_id} is at its final stage and has no next-stage handoff.")
        if to_agent != expected_to:
            _error(
                f"Invalid handoff for {task_id}: expected to '{expected_to}', got '{to_agent}'."
            )

        handoff_data = redact(handoff_data)
        handoff_data["from"] = from_agent
        handoff_data["to"] = to_agent
        handoff_data["task_id"] = task_id
        handoff_data["timestamp"] = _now()

        handoff_dir = _task_dir(task_id) / "handoffs"
        handoff_num = len(list(handoff_dir.glob("*.json"))) + 1
        handoff_path = handoff_dir / f"{handoff_num:02d}-{from_agent}-to-{to_agent}.json"
        _atomic_write_json(handoff_path, handoff_data)

        manifest["total_api_calls"] += 1
        _save_manifest(task_id, manifest)

    print(json.dumps({
        "recorded": str(handoff_path),
        "from": from_agent,
        "to": to_agent,
    }, indent=2))


def check_advance(task_id: str) -> None:
    with _state_lock():
        ok = _check_advance_gate(task_id)
    if not ok:
        sys.exit(1)
    print(json.dumps({"task_id": task_id, "advance_allowed": True}, indent=2))


def fail_stage(task_id: str, reason: str):
    """Record a stage failure (triggers RALF loop)."""
    if not isinstance(reason, str) or not reason.strip():
        _error("Failure reason must be a non-empty string.")
    with _state_lock():
        manifest = _load_manifest(task_id)
        if manifest.get("status") != "in_progress":
            _error(f"Task {task_id} is '{manifest.get('status')}', cannot record a failure.")
        stage = manifest.get("current_stage")
        if stage not in manifest.get("pipeline", []):
            _error(f"Current stage '{stage}' not in pipeline.")

        stage_iterations = manifest.setdefault("stage_iterations", {})
        stage_iteration = int(stage_iterations.get(stage, 0)) + 1
        stage_limit = RALF_STAGE_LIMITS.get(stage, 3)
        if stage_iteration > stage_limit:
            _error(f"Task {task_id} stage '{stage}' already reached its RALF cap.")
        stage_iterations[stage] = stage_iteration
        manifest["total_iterations"] = int(manifest.get("total_iterations", 0)) + 1
        blocked = stage_iteration >= stage_limit

        feedback_dir = _task_dir(task_id) / "feedback"
        feedback_num = len(list(feedback_dir.glob("*.json"))) + 1
        feedback = {
            "task_id": task_id,
            "stage": stage,
            "iteration": manifest["total_iterations"],
            "stage_iteration": stage_iteration,
            "max_iterations": stage_limit,
            "failure_reason": redact(reason.strip()),
            "terminal": blocked,
            "timestamp": _now(),
        }
        feedback_path = feedback_dir / f"{feedback_num:02d}-{stage}-fail.json"
        _atomic_write_json(feedback_path, feedback)

        if blocked:
            manifest["status"] = "blocked"
            manifest["blocked_at"] = _now()
            manifest["block_reason"] = (
                f"RALF cap reached for stage '{stage}' ({stage_iteration}/{stage_limit})"
            )
        _save_manifest(task_id, manifest)
        if blocked:
            _write_trajectory(manifest)
        output = {
            "task_id": task_id,
            "stage": stage,
            "iteration": manifest["total_iterations"],
            "feedback_recorded": str(feedback_path),
        }
        if blocked:
            output["status"] = "blocked"
    print(json.dumps(output, indent=2))


def complete_task(task_id: str):
    """Complete only the final pending stage; never bypass pipeline stages."""
    with _state_lock():
        manifest = _load_manifest(task_id)
        if manifest.get("status") != "in_progress":
            _error(f"Task {task_id} is '{manifest.get('status')}', cannot complete.")
        pipeline = manifest.get("pipeline", [])
        current = manifest.get("current_stage")
        completed = manifest.get("completed_stages", [])
        if not pipeline or current != pipeline[-1] or completed != pipeline[:-1]:
            _error(f"Task {task_id} cannot complete before every earlier pipeline stage.")
        manifest["completed_stages"].append(current)
        manifest["current_stage"] = None
        manifest["status"] = "completed"
        manifest["completed_at"] = _now()
        _save_manifest(task_id, manifest)
        _write_trajectory(manifest)
    print(json.dumps({"task_id": task_id, "status": "completed"}, indent=2))


def log_learning(task_id: str, learning_file: str):
    """Record a RALF learning entry."""
    with open(learning_file) as f:
        learning = json.load(f)

    learning["task_id"] = task_id
    learning["timestamp"] = _now()

    _validate_task_id(task_id)
    with _state_lock():
        _load_manifest(task_id)
        LOGS_DIR.mkdir(exist_ok=True)
        log_path = LOGS_DIR / f"{task_id}-learn.json"

        entries = []
        if log_path.exists():
            with log_path.open(encoding="utf-8") as handle:
                entries = json.load(handle)

        entries.append(redact(learning))
        _atomic_write_json(log_path, entries)

    print(json.dumps({"logged": str(log_path), "total_entries": len(entries)}, indent=2))


def list_tasks():
    """List all tasks with summary."""
    get_status(task_id=None)


def stale_tasks(days: int):
    """List in-progress tasks older than the requested age."""
    now = datetime.now(timezone.utc)
    with _state_lock():
        tasks = []
        for task_dir in sorted(STATE_DIR.glob("task-*")):
            if TASK_ID_PATTERN.fullmatch(task_dir.name) is None:
                continue
            manifest_path = task_dir / "manifest.json"
            if not manifest_path.exists():
                continue
            manifest = _load_manifest(task_dir.name)
            if manifest.get("status") != "in_progress":
                continue
            created = manifest.get("created")
            try:
                created_at = datetime.fromisoformat(created)
            except (TypeError, ValueError):
                age_days = None
            else:
                age_days = (now - created_at).total_seconds() / 86400
            if age_days is None or age_days >= days:
                tasks.append({
                    "task_id": manifest.get("task_id"),
                    "title": manifest.get("title"),
                    "current_stage": manifest.get("current_stage"),
                    "classification": manifest.get("classification"),
                    "created": created,
                    "age_days": None if age_days is None else round(age_days, 1),
                    "source_project": manifest.get("source_project"),
                })
    print(json.dumps(tasks, indent=2))


def main():
    parser = argparse.ArgumentParser(description="OJW Swarm State Manager")
    sub = parser.add_subparsers(dest="command")

    # create
    p_create = sub.add_parser("create", help="Create a new task")
    p_create.add_argument("title", help="Task title")
    p_create.add_argument("--classification", "-c", required=True,
                          choices=VALID_CLASSIFICATIONS,
                          help="Task classification")
    p_create.add_argument("--source-project", "-s", dest="source_project",
                          default=None,
                          help="Absolute path to the project the dispatch came "
                               "from. Defaults to cwd at invocation time.")
    p_create.add_argument("--parent", "-p", dest="parent", default=None,
                          help="Optional parent task ID. Registers the new "
                               "task as a child for decomposed sub-tasks.")

    # status
    p_status = sub.add_parser("status", help="Show task status")
    p_status.add_argument("task_id", nargs="?", help="Task ID (omit for all)")

    # advance
    p_advance = sub.add_parser("advance", help="Advance to next pipeline stage")
    p_advance.add_argument("task_id", help="Task ID")

    # check-advance
    p_check_advance = sub.add_parser(
        "check-advance",
        help="Check whether task can advance under the handoff stage gate",
    )
    p_check_advance.add_argument("task_id", help="Task ID")

    # handoff
    p_handoff = sub.add_parser("handoff", help="Record agent handoff")
    p_handoff.add_argument("task_id", help="Task ID")
    p_handoff.add_argument("--from", dest="from_agent", required=True)
    p_handoff.add_argument("--to", dest="to_agent", required=True)
    p_handoff.add_argument("--file", required=True, help="Handoff JSON file")

    # fail
    p_fail = sub.add_parser("fail", help="Record stage failure")
    p_fail.add_argument("task_id", help="Task ID")
    p_fail.add_argument("--reason", required=True, help="Failure reason")

    # complete
    p_complete = sub.add_parser("complete", help="Mark task completed")
    p_complete.add_argument("task_id", help="Task ID")

    # log-learn
    p_learn = sub.add_parser("log-learn", help="Record RALF learning")
    p_learn.add_argument("task_id", help="Task ID")
    p_learn.add_argument("--file", required=True, help="Learning JSON file")

    # list
    sub.add_parser("list", help="List all tasks")

    # stale
    p_stale = sub.add_parser("stale", help="List stale in-progress tasks")
    p_stale.add_argument("--days", type=int, default=14, help="Minimum age in days")

    args = parser.parse_args()

    if args.command == "create":
        create_task(args.title, args.classification,
                    args.source_project, args.parent)
    elif args.command == "status":
        get_status(args.task_id)
    elif args.command == "advance":
        advance_task(args.task_id)
    elif args.command == "check-advance":
        check_advance(args.task_id)
    elif args.command == "handoff":
        record_handoff(args.task_id, args.from_agent, args.to_agent, args.file)
    elif args.command == "fail":
        fail_stage(args.task_id, args.reason)
    elif args.command == "complete":
        complete_task(args.task_id)
    elif args.command == "log-learn":
        log_learning(args.task_id, args.file)
    elif args.command == "list":
        list_tasks()
    elif args.command == "stale":
        stale_tasks(args.days)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
