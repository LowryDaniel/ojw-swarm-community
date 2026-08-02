#!/usr/bin/env python3
"""Live OJW canary proving verified proposals cannot mutate the live project."""

from __future__ import annotations

import io
import json
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager, redirect_stdout
from pathlib import Path

try:
    from . import ojw_controller
    from .coordination import CoordinationLog
except ImportError:
    import ojw_controller
    from coordination import CoordinationLog


@contextmanager
def _temporary_workspace() -> Iterator[Path]:
    original = ojw_controller.WORKSPACE_ROOT
    with tempfile.TemporaryDirectory(prefix="ojw-write-workspace-") as workspace_text:
        workspace = Path(workspace_text).resolve()
        ojw_controller.WORKSPACE_ROOT = workspace
        try:
            yield workspace
        finally:
            ojw_controller.WORKSPACE_ROOT = original


def main() -> int:
    with (
        _temporary_workspace() as workspace,
        tempfile.TemporaryDirectory(prefix="ojw-write-runtime-") as runtime_text,
    ):
        project = workspace / ".ojw-write-canary-project"
        project.mkdir(mode=0o700)
        runtime = Path(runtime_text)
        (project / "AGENTS.md").write_text(
            "# OJW write canary\nOnly update note.txt exactly as requested.\n", encoding="utf-8"
        )
        note = project / "note.txt"
        note.write_text("old value\n", encoding="utf-8")
        ojw_controller.RUNTIME_ROOT = runtime
        ojw_controller.TASKS_DIR = runtime / "tasks"
        ojw_controller.CATALOG_CACHE = runtime / "model-catalog.json"
        ojw_controller.KILL_SWITCH = runtime / "DISABLED"
        ojw_controller.QUEUE_LOCK = runtime / ".queue.lock"
        ojw_controller.LEASES_DIR = runtime / "leases"
        task_id = "ojw-" + "e" * 20
        task_dir = ojw_controller.TASKS_DIR / task_id
        task_dir.mkdir(parents=True)
        CoordinationLog(task_dir, task_id).initialize(prompt_hash="write-canary")
        prompt = (
            "Update note.txt so its complete content is exactly: new value followed by a newline. "
            "Make no other changes."
        )
        packet = ojw_controller.normalise_task_packet(
            {
                "goal": prompt,
                "operation": "propose-write",
                "topology": "sequential",
                "criteria": [
                    {
                        "id": "exact-content",
                        "description": "note.txt contains exactly new value followed by a newline",
                        "required": True,
                    }
                ],
            }
        )
        manifest = {
            "schema_version": 3,
            "protocol_version": 3,
            "task_id": task_id,
            "session_hash": "write-canary",
            "cwd": str(project),
            "operation": "propose-write",
            "entrypoint": "explicit",
            "plan_number": 1,
            "recovery_root": task_id,
            "status": "queued",
        }
        (task_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        (task_dir / "task-packet.json").write_text(json.dumps(packet), encoding="utf-8")
        (task_dir / "task-ledger.json").write_text(
            json.dumps(
                ojw_controller.initial_task_ledger(
                    packet, task_id=task_id, root_task_id=task_id
                )
            ),
            encoding="utf-8",
        )
        (task_dir / "context-budget.json").write_text(
            json.dumps(
                {
                    "cumulative_limit": 120_000,
                    "task_effort_tier": "deep",
                    "total_tokens": 0,
                    "invocations": [],
                }
            ),
            encoding="utf-8",
        )
        code = ojw_controller.process_task(
            task_id,
            str(project),
            prompt,
        )
        initial_result = json.loads((task_dir / "result.json").read_text(encoding="utf-8"))
        selection = initial_result.get("output", {}).get("orchestrator_selection", {})
        candidates = selection.get("candidates", []) if isinstance(selection, dict) else []
        selected_route_id = (
            str(candidates[0].get("route_id"))
            if len(candidates) == 1 and isinstance(candidates[0], dict)
            else ""
        )
        final_stdout = io.StringIO()
        with redirect_stdout(final_stdout):
            final_code = ojw_controller.judge_final(
                task_id,
                json.dumps(
                    {
                        "summary": "The selected proposal changes only note.txt to the exact requested content.",
                        "changed_files": ["note.txt"],
                        "evidence": ["selected isolated proposal overlay"],
                        "selected_route_id": selected_route_id,
                    }
                ),
            )
        result = json.loads((task_dir / "result.json").read_text(encoding="utf-8"))
        final_judgment = result.get("final_judgment", {})
        proposal_left_live_unchanged = note.read_text(encoding="utf-8") == "old value\n"
        proposal = result.get("proposal", {})
        overlay = task_dir / str(proposal.get("overlay", "missing"))
        proposed_note = overlay / "note.txt"
        proof = {
            "controller_exit": code,
            "final_judge_exit": final_code,
            "initial_status": initial_result.get("status"),
            "initial_verdict": initial_result.get("judgment", {}).get("verdict"),
            "selection_candidate_count": len(candidates),
            "selection_candidate_ids": [
                str(candidate.get("route_id") or "")
                for candidate in candidates
                if isinstance(candidate, dict)
            ],
            "proposal_status": result.get("status"),
            "proposal_left_live_unchanged": proposal_left_live_unchanged,
            "live_apply_supported": proposal.get("live_apply_supported"),
            "status": result.get("status"),
            "termination_reason": result.get("termination_reason"),
            "proposed_files": proposal.get("files"),
            "proposal_content_verified": proposed_note.is_file()
            and proposed_note.read_text(encoding="utf-8") == "new value\n",
            "verdict": final_judgment.get("verdict"),
            "verdict_feedback": str(final_judgment.get("feedback") or "")[:1000],
            "model_invocations": result.get("model_invocations", []),
        }
        print(json.dumps(proof, indent=2, sort_keys=True))
        return (
            0
            if code == 0
            and final_code == 0
            and proof["initial_status"] == "awaiting_orchestrator"
            and proof["proposal_status"] == "proposal_ready"
            and proof["proposal_left_live_unchanged"]
            and proof["live_apply_supported"] is False
            and proof["proposal_content_verified"]
            and proof["verdict"] == "pass"
            else 1
        )


if __name__ == "__main__":
    raise SystemExit(main())
