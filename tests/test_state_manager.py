from __future__ import annotations

import json
import multiprocessing
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from scripts import state_manager


@pytest.fixture()
def isolated_state(tmp_path, monkeypatch):
    state_dir = tmp_path / "state"
    logs_dir = tmp_path / "logs"
    monkeypatch.setattr(state_manager, "STATE_DIR", state_dir)
    monkeypatch.setattr(state_manager, "LOGS_DIR", logs_dir)
    monkeypatch.setattr(state_manager, "TRAJECTORIES_LOG", logs_dir / "trajectories.jsonl")
    monkeypatch.delenv("OJW_STAGE_GATE", raising=False)
    return state_dir


def write_handoff(tmp_path, **data):
    path = tmp_path / "handoff.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def valid_handoff(tmp_path, **overrides):
    data = {
        "objective": "continue to the next stage",
        "constraints": [],
        "inputs_used": [],
        "deliverable": "a verified stage result",
        "success_criteria": ["the next stage can consume the result"],
    }
    data.update(overrides)
    return write_handoff(tmp_path, **data)


def manifest(state_dir, task_id):
    return json.loads((state_dir / task_id / "manifest.json").read_text(encoding="utf-8"))


def test_advance_blocks_without_required_handoff(isolated_state) -> None:
    task_id = state_manager.create_task("Blocked task", "new_feature")

    with pytest.raises(SystemExit) as exc:
        state_manager.advance_task(task_id)

    assert exc.value.code == 1
    data = manifest(isolated_state, task_id)
    assert data["current_stage"] == "planner"
    assert data["completed_stages"] == []


def test_advance_allows_matching_handoff(isolated_state, tmp_path) -> None:
    task_id = state_manager.create_task("Allowed task", "new_feature")
    handoff = valid_handoff(tmp_path, objective="research next", deliverable="handoff")
    state_manager.record_handoff(task_id, "planner", "researcher", str(handoff))

    state_manager.advance_task(task_id)

    data = manifest(isolated_state, task_id)
    assert data["current_stage"] == "researcher"
    assert data["completed_stages"] == ["planner"]


def test_warn_mode_allows_missing_handoff(isolated_state, monkeypatch) -> None:
    monkeypatch.setenv("OJW_STAGE_GATE", "warn")
    task_id = state_manager.create_task("Warn task", "new_feature")

    state_manager.advance_task(task_id)

    data = manifest(isolated_state, task_id)
    assert data["current_stage"] == "researcher"


def test_stale_tasks_reports_old_in_progress_tasks(isolated_state, capsys) -> None:
    task_id = state_manager.create_task("Old task", "new_feature")
    capsys.readouterr()
    data = manifest(isolated_state, task_id)
    data["created"] = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    (isolated_state / task_id / "manifest.json").write_text(
        json.dumps(data),
        encoding="utf-8",
    )

    state_manager.stale_tasks(days=14)

    output = json.loads(capsys.readouterr().out)
    assert output[0]["task_id"] == task_id
    assert output[0]["age_days"] >= 29


@pytest.mark.parametrize(
    "task_id",
    ["../task-001", "task-001/../../tmp", "task-1", "task-000", "task-0001", "task-001.json"],
)
def test_task_id_validation_blocks_noncanonical_paths(isolated_state, task_id) -> None:
    with pytest.raises(SystemExit) as exc:
        state_manager.get_status(task_id)

    assert exc.value.code == 1
    assert not (isolated_state.parent / "tmp").exists()


def test_task_directory_symlink_cannot_escape_state_root(isolated_state, tmp_path) -> None:
    outside = tmp_path / "outside" / "task-001"
    outside.mkdir(parents=True)
    (outside / "manifest.json").write_text(
        json.dumps({"task_id": "task-001"}),
        encoding="utf-8",
    )
    isolated_state.mkdir()
    (isolated_state / "task-001").symlink_to(outside, target_is_directory=True)

    with pytest.raises(SystemExit) as exc:
        state_manager.get_status("task-001")

    assert exc.value.code == 1


def test_manifest_and_handoff_json_are_mode_0600(isolated_state, tmp_path) -> None:
    task_id = state_manager.create_task("Private state", "small_fix")
    handoff = valid_handoff(tmp_path)
    state_manager.record_handoff(task_id, "implementer", "reviewer", str(handoff))

    manifest_path = isolated_state / task_id / "manifest.json"
    stored_handoff = next((isolated_state / task_id / "handoffs").glob("*.json"))

    assert stat.S_IMODE(manifest_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(stored_handoff.stat().st_mode) == 0o600
    assert json.loads(manifest_path.read_text(encoding="utf-8"))["task_id"] == task_id


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {
            "objective": "",
            "constraints": [],
            "inputs_used": [],
            "deliverable": "result",
            "success_criteria": ["works"],
        },
        {
            "objective": "next",
            "constraints": "none",
            "inputs_used": [],
            "deliverable": "result",
            "success_criteria": ["works"],
        },
        {
            "objective": "next",
            "constraints": [],
            "inputs_used": [],
            "deliverable": "result",
            "success_criteria": [],
        },
    ],
)
def test_handoff_rejects_empty_or_invalid_schema(isolated_state, tmp_path, payload) -> None:
    task_id = state_manager.create_task("Schema validation", "small_fix")
    handoff = write_handoff(tmp_path, **payload)

    with pytest.raises(SystemExit) as exc:
        state_manager.record_handoff(task_id, "implementer", "reviewer", str(handoff))

    assert exc.value.code == 1
    assert list((isolated_state / task_id / "handoffs").glob("*.json")) == []


@pytest.mark.parametrize(
    ("from_agent", "to_agent"),
    [("reviewer", "implementer"), ("implementer", "tester")],
)
def test_handoff_must_match_current_stage_transition(
    isolated_state, tmp_path, from_agent, to_agent
) -> None:
    task_id = state_manager.create_task("Transition validation", "small_fix")
    handoff = valid_handoff(tmp_path)

    with pytest.raises(SystemExit) as exc:
        state_manager.record_handoff(task_id, from_agent, to_agent, str(handoff))

    assert exc.value.code == 1
    assert list((isolated_state / task_id / "handoffs").glob("*.json")) == []


def test_direct_complete_cannot_bypass_remaining_stages(isolated_state) -> None:
    task_id = state_manager.create_task("Do not skip", "new_feature")

    with pytest.raises(SystemExit) as exc:
        state_manager.complete_task(task_id)

    assert exc.value.code == 1
    data = manifest(isolated_state, task_id)
    assert data["status"] == "in_progress"
    assert data["current_stage"] == "planner"
    assert data["completed_stages"] == []


def test_direct_complete_finishes_only_the_final_stage(isolated_state, tmp_path) -> None:
    task_id = state_manager.create_task("Finish safely", "small_fix")
    handoff = valid_handoff(tmp_path)
    state_manager.record_handoff(task_id, "implementer", "reviewer", str(handoff))
    state_manager.advance_task(task_id)

    state_manager.complete_task(task_id)

    data = manifest(isolated_state, task_id)
    assert data["status"] == "completed"
    assert data["current_stage"] is None
    assert data["completed_stages"] == ["implementer", "reviewer"]


def test_ralf_failures_block_at_stage_cap(isolated_state) -> None:
    task_id = state_manager.create_task("Bounded retry", "small_fix")

    for attempt in range(1, 4):
        state_manager.fail_stage(task_id, f"attempt {attempt} failed")

    data = manifest(isolated_state, task_id)
    assert data["status"] == "blocked"
    assert data["current_stage"] == "implementer"
    assert data["total_iterations"] == 3
    assert data["stage_iterations"] == {"implementer": 3}
    assert len(list((isolated_state / task_id / "feedback").glob("*.json"))) == 3

    with pytest.raises(SystemExit) as exc:
        state_manager.fail_stage(task_id, "must not retry again")

    assert exc.value.code == 1
    assert len(list((isolated_state / task_id / "feedback").glob("*.json"))) == 3


def _create_task_in_process(state_dir: str, logs_dir: str, title: str, queue) -> None:
    from scripts import state_manager as child_state_manager

    child_state_manager.STATE_DIR = Path(state_dir)
    child_state_manager.LOGS_DIR = Path(logs_dir)
    child_state_manager.TRAJECTORIES_LOG = Path(logs_dir) / "trajectories.jsonl"
    queue.put(child_state_manager.create_task(title, "small_fix"))


def test_parallel_task_creation_allocates_unique_ids(isolated_state) -> None:
    context = multiprocessing.get_context("fork")
    queue = context.Queue()
    processes = [
        context.Process(
            target=_create_task_in_process,
            args=(str(isolated_state), str(isolated_state.parent / "logs"), f"Task {index}", queue),
        )
        for index in range(6)
    ]

    for process in processes:
        process.start()
    for process in processes:
        process.join(timeout=10)

    assert all(process.exitcode == 0 for process in processes)
    task_ids = sorted(queue.get(timeout=1) for _ in processes)
    assert task_ids == [f"task-{index:03d}" for index in range(1, 7)]
    assert len(list(isolated_state.glob("task-*/manifest.json"))) == 6
