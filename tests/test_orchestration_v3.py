from __future__ import annotations

import hashlib
import io
import json
import sys
from pathlib import Path

import pytest

from scripts import install_codex_hooks, ojw_controller, orchestration
from scripts.codex_worker import CodexWorker, Usage, WorkerResult, WorkerSpec

FINAL_TASK_ID = "ojw-" + "f" * 20


def _packet(topology: str = "hybrid", parallelism: int | None = None) -> dict:
    packet: dict = {
        "goal": "Compare and implement bounded approaches.",
        "criteria": [{"id": "correct", "description": "Correct result"}],
        "topology": topology,
        "operation": "read",
        "subtasks": [
            {"id": "research", "goal": "Research options", "criteria_ids": ["correct"]},
            {
                "id": "build",
                "goal": "Build from research",
                "depends_on": ["research"],
                "criteria_ids": ["correct"],
            },
        ],
    }
    if parallelism is not None:
        packet["parallelism"] = parallelism
    return packet


def _worker_result(route_id: str, output: dict, *, status: str = "completed") -> WorkerResult:
    return WorkerResult(
        task_id="task",
        route_id=route_id,
        status=status,
        termination_reason="success" if status == "completed" else "worker_error",
        started_at=1.0,
        finished_at=2.0,
        command=("mock",),
        structured_output=output,
        usage=Usage(input_tokens=1, output_tokens=1),
    )


def test_ultra_is_highest_effort_and_headless_workers_never_enable_multi_agent(tmp_path: Path) -> None:
    assert orchestration.EFFORT_ORDER[-1] == "ultra"
    assert ojw_controller.EFFORT_RANK["ultra"] > ojw_controller.EFFORT_RANK["max"]
    assert ojw_controller.EFFORT_RANK["ultra"] == max(ojw_controller.EFFORT_RANK.values())

    command = CodexWorker().build_command(
        WorkerSpec(
            task_id="task",
            route_id="ultra-worker",
            prompt="Complete one bounded task.",
            cwd=tmp_path,
            model="gpt-5.6-sol",
            effort="ultra",
        )
    )

    assert "features.multi_agent=false" in command
    assert "features.multi_agent=true" not in command


@pytest.mark.parametrize(
    ("topology", "requested", "expected"),
    [
        ("sequential", 4, 1),
        ("parallel_section", 1, 2),
        ("parallel_alternatives", 9, 4),
        ("hybrid", None, 3),
    ],
)
def test_packet_normalisation_covers_every_topology_and_bounds_parallelism(
    topology: str, requested: int | None, expected: int
) -> None:
    normalised = orchestration.normalise_task_packet(_packet(topology, requested))

    assert normalised["protocol_version"] == 3
    assert normalised["topology"] == topology
    assert normalised["parallelism"] == expected
    assert normalised["subtasks"][1]["depends_on"] == ["research"]


def test_packet_normalisation_preserves_unique_declared_capabilities_and_rejects_unknown() -> None:
    normalised = orchestration.normalise_task_packet(
        {
            **_packet("sequential"),
            "required_capabilities": [
                "bounded_project_read",
                "registered_project_verifier",
                "bounded_project_read",
            ],
        }
    )

    assert normalised["required_capabilities"] == [
        "bounded_project_read",
        "registered_project_verifier",
    ]
    with pytest.raises(ValueError, match="unknown required capability"):
        orchestration.normalise_task_packet(
            {**_packet("sequential"), "required_capabilities": ["shell_magic"]}
        )


def test_investigative_worker_loop_requires_an_explicit_reason() -> None:
    default_packet = orchestration.normalise_task_packet(_packet("sequential"))
    assert default_packet["metadata"]["worker_loop_mode"] == "single_action"

    with pytest.raises(ValueError, match="investigative_reason"):
        orchestration.normalise_task_packet(
            {
                **_packet("sequential"),
                "metadata": {"worker_loop_mode": "investigative"},
            }
        )

    investigative = orchestration.normalise_task_packet(
        {
            **_packet("sequential"),
            "metadata": {
                "worker_loop_mode": "investigative",
                "investigative_reason": "Compare three exact source paths.",
            },
        }
    )
    assert investigative["metadata"]["worker_loop_mode"] == "investigative"
    assert (
        investigative["metadata"]["investigative_reason"]
        == "Compare three exact source paths."
    )


def test_packet_subtasks_require_exact_nonempty_known_criteria() -> None:
    with pytest.raises(ValueError, match="criteria must not be empty"):
        orchestration.normalise_task_packet({**_packet("sequential"), "criteria": []})
    with pytest.raises(ValueError, match="criteria must be valid and unique"):
        orchestration.normalise_task_packet(
            {
                **_packet("sequential"),
                "criteria": [
                    {"id": "correct", "description": "First"},
                    {"id": "correct", "description": "Duplicate"},
                ],
            }
        )
    with pytest.raises(ValueError, match="criteria_ids must not be empty"):
        orchestration.normalise_task_packet(
            {
                **_packet("sequential"),
                "subtasks": [
                    {"id": "inspect", "goal": "Inspect", "criteria_ids": []}
                ],
            }
        )
    with pytest.raises(ValueError, match="unknown criterion"):
        orchestration.normalise_task_packet(
            {
                **_packet("sequential"),
                "subtasks": [
                    {
                        "id": "inspect",
                        "goal": "Inspect",
                        "criteria_ids": ["not-declared"],
                    }
                ],
            }
        )

    normalised = orchestration.normalise_task_packet(
        {
            **_packet("sequential"),
            "subtasks": [{"id": "inspect", "goal": "Inspect"}],
        }
    )
    assert normalised["subtasks"][0]["criteria_ids"] == ["correct"]


def test_parallel_branch_cannot_pass_by_judging_an_undeclared_criterion(
    tmp_path: Path,
) -> None:
    task_dir = tmp_path / "task"
    task_dir.mkdir()
    (task_dir / "manifest.json").write_text(
        json.dumps({"protocol_version": 3, "recovery_round": 0}),
        encoding="utf-8",
    )

    class WrongCriterionWorker:
        def __init__(self) -> None:
            self.calls = 0

        def run(self, spec):
            self.calls += 1
            if spec.role == "worker":
                return _worker_result(
                    spec.route_id,
                    {"status": "completed", "summary": "Claimed completion"},
                )
            return _worker_result(
                spec.route_id,
                {
                    "verdict": "pass",
                    "criteria": [
                        {
                            "id": "invented",
                            "verdict": "pass",
                            "evidence": ["irrelevant"],
                        }
                    ],
                    "feedback": "",
                    "evidence": [],
                    "new_information": [],
                    "actionable_blocker": None,
                    "blocker_narrowed": False,
                    "uncertainty": "low",
                },
            )

    result = ojw_controller._run_parallel_workers(
        WrongCriterionWorker(),
        task_id="ojw-" + "d" * 20,
        attempt_id="attempt",
        prompt="Inspect only the declared criterion.",
        route={
            "parallelism": 1,
            "topology": "parallel_alternatives",
            "permission_scope": "read_only",
            "registered_verifier": False,
            "model": "gpt-5.6-terra",
            "effort": "medium",
            "project_cwd": str(tmp_path),
            "criteria": [
                {
                    "id": "declared",
                    "description": "Declared acceptance criterion",
                    "required": True,
                }
            ],
        },
        task_dir=task_dir,
        branch_prompts=["Inspect the declared criterion."],
        branch_criteria=[
            [
                {
                    "id": "declared",
                    "description": "Declared acceptance criterion",
                    "required": True,
                }
            ]
        ],
    )

    assert result.structured_output["status"] == "blocked"
    judgment = json.loads(
        (task_dir / "attempt-branch-1-judgment.json").read_text(encoding="utf-8")
    )
    assert judgment["verdict"] == "not_judgeable"
    assert [item["id"] for item in judgment["criteria"]] == ["declared"]


def test_capability_preflight_falls_back_before_any_model_invocation(
    tmp_path: Path, monkeypatch
) -> None:
    task_id = "ojw-" + "c" * 20
    workspace = tmp_path / "AI"
    project = workspace / "project"
    task_dir = tmp_path / "tasks" / task_id
    project.mkdir(parents=True)
    task_dir.mkdir(parents=True)
    (project / "AGENTS.md").write_text("# project\n", encoding="utf-8")
    packet = orchestration.normalise_task_packet(
        {
            **_packet("sequential"),
            "required_capabilities": ["sqlite_query"],
        }
    )
    (task_dir / "manifest.json").write_text(
        json.dumps(
            {
                "task_id": task_id,
                "protocol_version": 3,
                "session_hash": "session",
                "entrypoint": "explicit",
                "operation": "read",
                "status": "queued",
            }
        ),
        encoding="utf-8",
    )
    (task_dir / "task-packet.json").write_text(json.dumps(packet), encoding="utf-8")
    (task_dir / "task-ledger.json").write_text(
        json.dumps(
            orchestration.initial_task_ledger(
                packet, task_id=task_id, root_task_id=task_id
            )
        ),
        encoding="utf-8",
    )
    ojw_controller.CoordinationLog(task_dir, task_id).initialize(prompt_hash="test")
    monkeypatch.setattr(ojw_controller, "WORKSPACE_ROOT", workspace)
    monkeypatch.setattr(ojw_controller, "TASKS_DIR", task_dir.parent)
    monkeypatch.setattr(ojw_controller, "QUEUE_LOCK", tmp_path / ".queue.lock")

    class NeverInvoke:
        def run(self, _spec):
            pytest.fail("capability preflight invoked a model")

    assert (
            ojw_controller._process_task_locked(
                task_id, str(project), packet["goal"], worker=NeverInvoke()
        )
        == 2
    )
    result = json.loads((task_dir / "result.json").read_text(encoding="utf-8"))
    manifest = json.loads((task_dir / "manifest.json").read_text(encoding="utf-8"))
    assert result["status"] == "orchestrator_fallback_required"
    assert result["termination_reason"] == "capability_preflight_failed"
    assert result["capability_preflight"]["missing"] == ["sqlite_query"]
    assert result["model_invocations"] == []
    assert manifest["status"] == "orchestrator_fallback_required"


def test_research_controller_default_is_parallel_and_bounded(tmp_path: Path, monkeypatch) -> None:
    workspace = tmp_path / "AI"
    project = workspace / "project"
    project.mkdir(parents=True)
    (project / "AGENTS.md").write_text("# project\n", encoding="utf-8")
    monkeypatch.setattr(ojw_controller, "WORKSPACE_ROOT", workspace)

    route = ojw_controller._validated_route(
        {"task_kind": "research", "parallelism": 1},
        "Research independent implementation approaches.",
        str(project),
    )

    assert route["topology"] == "parallel_section"
    assert 2 <= route["parallelism"] <= 4
    assert route["parallelism"] == 3
    assert route["validated_ultra"] is False


def test_dependency_ready_scheduling_respects_hybrid_and_sequential_topology() -> None:
    hybrid = orchestration.normalise_task_packet(_packet("hybrid", 2))
    assert [item["id"] for item in orchestration.ready_subtasks(hybrid)] == ["research"]
    assert [item["id"] for item in orchestration.ready_subtasks(hybrid, completed_ids=["research"])] == [
        "build"
    ]

    sequential = orchestration.normalise_task_packet(
        {
            **_packet("sequential"),
            "subtasks": [
                {"id": "first", "goal": "First"},
                {"id": "second", "goal": "Second"},
            ],
        }
    )
    prompts, ids, _criteria = ojw_controller._v3_subtask_prompts(
        sequential,
        {"subtasks": {"first": {"status": "pending"}, "second": {"status": "pending"}}},
    )

    assert ids == ["first"]
    assert len(prompts) == 1


def test_v3_subtask_prompts_preserve_bounded_parent_context() -> None:
    packet = orchestration.normalise_task_packet(
        {
            **_packet("parallel_section", 2),
            "goal": "Audit the exact controller files.",
            "constraints": ["Stay read-only.", "Do not inspect sibling projects."],
            "context_refs": ["scripts/ojw_controller.py", "tests/test_orchestration_v3.py"],
            "subtasks": [
                {
                    "id": "first",
                    "goal": "Inspect prompt construction.",
                    "criteria_ids": ["correct"],
                },
                {
                    "id": "second",
                    "goal": "Inspect unrelated fallback behavior.",
                    "criteria_ids": ["correct"],
                },
            ],
        }
    )

    prompts, ids, criteria = ojw_controller._v3_subtask_prompts(
        packet,
        {"subtasks": {"first": {"status": "pending"}, "second": {"status": "pending"}}},
    )

    assert ids == ["first", "second"]
    assert len(criteria) == 2
    assert all("Parent goal: Audit the exact controller files." in prompt for prompt in prompts)
    assert all("- correct: Correct result" in prompt for prompt in prompts)
    assert all("- Stay read-only." in prompt for prompt in prompts)
    assert all("- scripts/ojw_controller.py" in prompt for prompt in prompts)
    assert "Inspect unrelated fallback behavior." not in prompts[0]
    assert "Inspect prompt construction." not in prompts[1]


def test_v3_parallel_subtask_prompts_keep_the_worker_safety_wrapper() -> None:
    prompts = ojw_controller._v3_wrapped_branch_prompts(
        ["First bounded subtask.", "Second bounded subtask."],
        {"permission_scope": "read_only"},
    )

    assert len(prompts) == 2
    assert all("bounded OJW headless model worker" in prompt for prompt in prompts)
    assert all("This is a read-only task" in prompt for prompt in prompts)
    assert "First bounded subtask." in prompts[0]
    assert "Second bounded subtask." not in prompts[0]
    assert "Second bounded subtask." in prompts[1]
    assert "First bounded subtask." not in prompts[1]


def test_progress_only_counts_the_four_v3_semantic_improvements() -> None:
    previous = {
        "criteria": [{"id": "a", "verdict": "fail", "evidence": ["old"]}],
        "new_information": [{"fact": "known", "verified": True}],
        "actionable_blocker": "Need a detailed reproducible failure from the integration test.",
    }
    current = {
        "criteria": [
            {"id": "a", "verdict": "pass", "evidence": ["old", "new"]},
            {"id": "b", "verdict": "fail", "evidence": ["proof"]},
        ],
        "new_information": [
            {"fact": "known", "verified": True},
            {"fact": "verified missing fact", "verified": True},
        ],
        "actionable_blocker": "Need failing test.",
        "blocker_narrowed": True,
    }
    progress = orchestration.classify_progress(previous, current)
    unchanged = orchestration.classify_progress(current, current)

    assert progress["made_progress"] is True
    assert progress["reasons"] == [
        "newly_passed_criterion",
        "stronger_required_evidence",
        "verified_missing_fact",
        "narrowed_actionable_blocker",
    ]
    assert unchanged["made_progress"] is False
    assert unchanged["reasons"] == []


def test_optional_or_still_failing_criterion_evidence_is_not_progress() -> None:
    previous = {
        "criteria": [
            {"id": "required", "required": True, "verdict": "fail", "evidence": ["old"]},
            {"id": "optional", "required": False, "verdict": "fail", "evidence": ["old"]},
        ]
    }
    current = {
        "criteria": [
            {
                "id": "required",
                "required": True,
                "verdict": "fail",
                "evidence": ["old", "new"],
            },
            {
                "id": "optional",
                "required": False,
                "verdict": "fail",
                "evidence": ["old", "new"],
            },
        ]
    }

    progress = orchestration.classify_progress(previous, current)

    assert progress["made_progress"] is False
    assert progress["stronger_evidence_criteria"] == []


def test_unverified_string_fact_is_not_verified_progress() -> None:
    progress = orchestration.classify_progress(
        {"criteria": [], "new_information": []},
        {"criteria": [], "new_information": ["unverified worker claim"]},
    )

    assert progress["made_progress"] is False
    assert progress["verified_new_information"] == []


def test_shorter_blocker_without_explicit_narrowing_evidence_is_not_progress() -> None:
    progress = orchestration.classify_progress(
        {
            "criteria": [],
            "actionable_blocker": "Need a detailed reproducible failure from the integration test.",
        },
        {"criteria": [], "actionable_blocker": "Need failing test."},
    )

    assert progress["made_progress"] is False
    assert progress["narrowed_actionable_blocker"] is None


def test_missing_context_paraphrase_returns_to_orchestrator_without_resetting_progress() -> None:
    previous = {
        "criteria": [],
        "new_information": [
            {
                "fact": "The requested source files are unavailable in the declared project.",
                "verified": True,
            }
        ],
        "actionable_blocker": "Supply the source files before the task can continue.",
    }
    current = {
        "criteria": [],
        "new_information": [
            {
                "fact": "The requested documents are not found at the supplied paths.",
                "verified": True,
            }
        ],
        "actionable_blocker": "Provide the documents or their correct project-relative paths.",
        "blocker_narrowed": True,
    }

    progress = orchestration.classify_progress(previous, current)
    state, action = orchestration.retry_transition(
        orchestration.RetryState(),
        verdict="blocked",
        made_progress=progress["made_progress"],
        orchestrator_input_required=orchestration.orchestrator_context_required(current),
    )

    assert progress["made_progress"] is False
    assert progress["verified_new_information"] == []
    assert progress["narrowed_actionable_blocker"] is None
    assert action == "orchestrator_fallback_required"
    assert (state.cohort_in_plan, state.total_cohorts) == (1, 1)


def test_generic_fact_paraphrase_does_not_reset_progress_counter() -> None:
    progress = orchestration.classify_progress(
        {
            "criteria": [],
            "new_information": [
                {
                    "fact": "Independent topics may be queued to reduce elapsed research time.",
                    "verified": True,
                }
            ],
        },
        {
            "criteria": [],
            "new_information": [
                {
                    "fact": "Independent research topics can be queued to reduce elapsed research time.",
                    "verified": True,
                }
            ],
        },
    )

    assert progress["made_progress"] is False
    assert progress["verified_new_information"] == []


def test_retry_accounting_separates_infrastructure_and_requires_ultra_parent_fallback() -> None:
    policy = orchestration.DEFAULT_RETRY_POLICY
    assert (policy.max_plans, policy.max_cohorts_per_plan, policy.no_progress_replan_after, policy.max_total_cohorts) == (
        3,
        4,
        3,
        12,
    )

    state, action = orchestration.retry_transition(
        orchestration.RetryState(), verdict="fail", made_progress=False, infrastructure_failure=True
    )
    assert action == "retry_same_route"
    assert (state.cohort_in_plan, state.total_cohorts, state.infrastructure_failures) == (0, 0, 1)
    state, action = orchestration.retry_transition(
        state, verdict="fail", made_progress=False, infrastructure_failure=True
    )
    assert action == "switch_route"
    assert (state.cohort_in_plan, state.total_cohorts) == (0, 0)

    state = orchestration.RetryState()
    for _ in range(3):
        state, action = orchestration.retry_transition(state, verdict="fail", made_progress=False)
    assert action == "replan_required"
    state, action = orchestration.retry_transition(
        orchestration.RetryState(plan_number=3, cohort_in_plan=3, total_cohorts=11),
        verdict="fail",
        made_progress=False,
    )
    assert action == "orchestrator_fallback_required"
    assert (state.cohort_in_plan, state.total_cohorts) == (4, 12)


def test_same_blocker_fingerprint_falls_back_after_two_while_distinct_blockers_replan_at_three() -> None:
    repeated = orchestration.blocker_fingerprint(
        {"actionable_blocker": "The exact SQLite evidence is unavailable to this worker."}
    )
    assert repeated
    assert repeated == orchestration.blocker_fingerprint(
        {"actionable_blocker": "The exact SQLite evidence is unavailable to this worker."}
    )

    state = orchestration.RetryState()
    state, action = orchestration.retry_transition(
        state,
        verdict="fail",
        made_progress=False,
        blocker_fingerprint=repeated,
    )
    assert action == "retry_cohort"
    assert state.same_blocker_count == 1
    state, action = orchestration.retry_transition(
        state,
        verdict="fail",
        made_progress=False,
        blocker_fingerprint=repeated,
    )
    assert action == "orchestrator_fallback_required"
    assert state.same_blocker_count == 2

    state = orchestration.RetryState()
    for blocker in ("first failure", "second failure", "third failure"):
        state, action = orchestration.retry_transition(
            state,
            verdict="fail",
            made_progress=False,
            blocker_fingerprint=orchestration.blocker_fingerprint(
                {"actionable_blocker": blocker}
            ),
        )
    assert action == "replan_required"
    assert state.same_blocker_count == 1


def test_judgment_event_is_complete_only_once_and_pass_candidates_keep_input_order() -> None:
    events = [{"event_type": "judgment", "worker_result_id": "one"}]
    assert orchestration.judgment_complete("one", events) is True
    assert orchestration.judgment_complete("missing", events) is False
    assert orchestration.judgment_complete("one", events * 2) is False

    retained = orchestration.retain_pass_candidates(
        [
            {"worker_result_id": "first", "remaining_risk": "high"},
            {"worker_result_id": "second", "remaining_risk": "low"},
            {"worker_result_id": "third", "risk_score": 0},
        ],
        [
            {"worker_result_id": "third", "verdict": "fail"},
            {"worker_result_id": "second", "verdict": "pass"},
            {"worker_result_id": "first", "verdict": "pass"},
        ],
    )

    assert [item["worker_result"]["worker_result_id"] for item in retained] == ["first", "second"]


def test_controller_judgment_event_append_is_idempotent_per_worker_result(
    tmp_path: Path, monkeypatch
) -> None:
    tasks = tmp_path / "tasks"
    task_dir = tasks / "task"
    task_dir.mkdir(parents=True)
    (task_dir / "manifest.json").write_text(
        json.dumps({"task_id": "task", "protocol_version": 3, "plan_number": 1}),
        encoding="utf-8",
    )
    monkeypatch.setattr(ojw_controller, "TASKS_DIR", tasks)
    monkeypatch.setattr(ojw_controller, "QUEUE_LOCK", tmp_path / ".queue.lock")

    for _ in range(2):
        ojw_controller._append_v3_event(
            task_dir,
            "judgment",
            worker_result_id="worker-result",
            judgment_id="stable-judgment",
            verdict="pass",
        )

    events = [
        json.loads(line)
        for line in (task_dir / "progress-ledger.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert [
        event
        for event in events
        if event["event_type"] == "judgment"
        and event["worker_result_id"] == "worker-result"
    ] == [events[0]]


def test_final_controller_evidence_proves_selection_overlay_and_live_base(tmp_path: Path) -> None:
    project = tmp_path / "project"
    task_dir = tmp_path / "task"
    overlay = task_dir / "overlay-branch-2"
    project.mkdir()
    overlay.mkdir(parents=True)
    live_content = b"ORIGINAL\n"
    (project / "note.txt").write_bytes(live_content)
    (overlay / "note.txt").write_text(
        "OJW v3 ready with judged parallel workers\n", encoding="utf-8"
    )
    (task_dir / "overlay-branch-2-base.json").write_text(
        json.dumps(
            {
                "files": {
                    "note.txt": {
                        "exists": True,
                        "sha256": hashlib.sha256(live_content).hexdigest(),
                        "mode": 0o644,
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    selected = {
        "route_id": "branch-2",
        "proposal_overlay": overlay.name,
        "output": {"changed_files": ["note.txt"]},
    }
    source_selection = {"candidates": [{"route_id": "branch-1"}, selected]}

    evidence = ojw_controller._final_controller_evidence(
        result={"judgment": {"verdict": "pass"}, "output": {"evidence": ["branches"]}},
        source_selection=source_selection,
        selected_candidate=selected,
        selected_overlay=overlay,
        project_root=project,
    )

    assert len(evidence["source_selection"]["candidates"]) == 2
    assert evidence["selected_candidate"]["route_id"] == "branch-2"
    assert evidence["selected_overlay"]["files"] == ["note.txt"]
    assert evidence["selected_overlay"]["live_apply_supported"] is False
    assert evidence["selected_overlay"]["live_base_matches"] == [
        {"path": "note.txt", "live_matches_recorded_base": True}
    ]


def test_jury_triggers_for_uncertainty_and_uses_majority_without_tie_passes() -> None:
    assert orchestration.jury_trigger({"uncertainty": "low"})["required"] is False
    assert orchestration.jury_trigger({"uncertainty": "medium"}) == {
        "required": True,
        "reasons": ["judge_uncertainty"],
    }
    assert orchestration.aggregate_votes(
        {"verdict": "pass"}, [{"verdict": "pass"}, {"verdict": "fail"}]
    )["verdict"] == "pass"
    assert orchestration.aggregate_votes(
        {"verdict": "pass"}, [{"verdict": "fail"}]
    )["verdict"] == "uncertain"
    assert orchestration.aggregate_votes(
        {"verdict": "pass"}, [{"verdict": "pass"}], deterministic_veto=True
    )["verdict"] == "fail"


@pytest.mark.parametrize(
    ("trigger_kwargs", "expected_reason"),
    [
        ({"deterministic_conflict": True}, "deterministic_semantic_conflict"),
        ({"final_combination": True}, "final_combination"),
        ({"explicit_ambiguity": True}, "explicit_ambiguity"),
    ],
)
def test_jury_trigger_covers_controller_conflict_and_final_cases(
    trigger_kwargs: dict, expected_reason: str
) -> None:
    trigger = orchestration.jury_trigger({"uncertainty": "low"}, **trigger_kwargs)

    assert trigger == {"required": True, "reasons": [expected_reason]}


@pytest.mark.parametrize(
    ("primary", "jurors"),
    [
        ({"verdict": "uncertain"}, []),
        ({"verdict": "pass"}, [{"verdict": "invalid"}]),
        ({"verdict": "invalid"}, [{"verdict": "pass"}]),
        ({"verdict": "blocked"}, [{"verdict": "not_judgeable"}]),
    ],
)
def test_invalid_or_insufficient_jury_votes_never_pass(primary: dict, jurors: list[dict]) -> None:
    assert orchestration.aggregate_votes(primary, jurors)["verdict"] != "pass"


def test_judgment_panel_stops_after_first_juror_infrastructure_failure(
    tmp_path: Path, monkeypatch
) -> None:
    calls: list[tuple[str, int]] = []

    def fake_judge_once(_worker, **kwargs):
        kind = str(kwargs["kind"])
        juror = int(kwargs.get("juror", 0))
        calls.append((kind, juror))
        if kind == "primary":
            return (
                {
                    "verdict": "pass",
                    "criteria": [
                        {
                            "id": "bounded",
                            "verdict": "pass",
                            "evidence": ["bounded evidence"],
                        }
                    ],
                    "feedback": "",
                    "evidence": ["bounded evidence"],
                    "new_information": [],
                    "actionable_blocker": None,
                    "blocker_narrowed": False,
                    "uncertainty": "medium",
                    "judge_kind": "primary",
                    "judge_status": "completed",
                },
                [{"role": "verifier", "status": "completed"}],
            )
        return (
            {
                "verdict": "not_judgeable",
                "criteria": [],
                "feedback": "juror infrastructure failed",
                "evidence": [],
                "new_information": [],
                "actionable_blocker": None,
                "blocker_narrowed": False,
                "uncertainty": "high",
                "judge_kind": "juror",
                "judge_status": "infrastructure_failure",
            },
            [{"role": "verifier", "status": "timeout"}],
        )

    monkeypatch.setattr(ojw_controller, "_run_judge_once", fake_judge_once)
    judgment, invocations = ojw_controller._run_judgment_panel(
        object(),
        task_id=FINAL_TASK_ID,
        task_dir=tmp_path,
        result_id="bounded-result",
        prompt="Judge bounded evidence.",
        route={},
        result_payload={"status": "completed", "output": {"summary": "bounded"}},
        criteria=[
            {
                "id": "bounded",
                "description": "The result is bounded.",
                "required": True,
            }
        ],
    )

    assert calls == [("primary", 0), ("juror", 1)]
    assert len(invocations) == 2
    assert judgment["verdict"] != "pass"
    assert len(judgment["jury"]["jurors"]) == 1


def test_escalation_reaches_sol_ultra(codex_profile) -> None:
    escalated = ojw_controller._escalated({"model": "gpt-5.6-sol", "effort": "max"})
    assert escalated is not None
    assert (escalated["model"], escalated["effort"], escalated["validated_ultra"]) == (
        "gpt-5.6-sol",
        "ultra",
        False,
    )
    assert ojw_controller._route_for_plan({"model": "gpt-5.6-terra", "effort": "medium"}, 3)[
        "effort"
    ] == "ultra"


def test_ordinary_parallel_branches_are_independently_judged_without_ultra_gate(
    tmp_path: Path, monkeypatch
) -> None:
    tasks = tmp_path / "tasks"
    task_dir = tasks / "task"
    task_dir.mkdir(parents=True)
    (task_dir / "manifest.json").write_text(
        json.dumps({"task_id": "task", "protocol_version": 3, "plan_number": 1}),
        encoding="utf-8",
    )
    monkeypatch.setattr(ojw_controller, "TASKS_DIR", tasks)
    monkeypatch.setattr(ojw_controller, "QUEUE_LOCK", tmp_path / ".queue.lock")
    monkeypatch.setattr(ojw_controller, "LEASES_DIR", tmp_path / "leases")

    class StubWorker:
        def __init__(self) -> None:
            self.specs = []

        def run(self, spec):
            self.specs.append(spec)
            if spec.role == "worker":
                return _worker_result(
                    spec.route_id,
                    {"status": "completed", "summary": spec.route_id, "needs_user": False},
                )
            criterion_id = "first" if "branch-1" in spec.route_id else "second"
            return _worker_result(
                spec.route_id,
                {
                    "verdict": "pass",
                    "criteria": [
                        {
                            "id": criterion_id,
                            "verdict": "pass",
                            "evidence": [f"{criterion_id}-evidence"],
                            "feedback": "",
                        }
                    ],
                    "uncertainty": "low",
                },
            )

    worker = StubWorker()
    result = ojw_controller._run_parallel_workers(
        worker,
        task_id="task",
        attempt_id="attempt",
        prompt="Compare two independent approaches.",
        route={
            "parallelism": 2,
            "topology": "parallel_section",
            "task_kind": "parallel",
            "model": "gpt-5.6-terra",
            "effort": "medium",
            "permission_scope": "read_only",
            "project_cwd": str(tmp_path),
            "registered_verifier": False,
            "validated_ultra": False,
        },
        task_dir=task_dir,
        branch_prompts=["First bounded approach.", "Second bounded approach."],
        branch_criteria=[
            [{"id": "first", "description": "First criterion", "required": True}],
            [{"id": "second", "description": "Second criterion", "required": True}],
        ],
    )

    assert result.diagnostics["parallel_judged"] is True
    assert result.diagnostics["parallel_judgment_count"] == 2
    assert [spec.role for spec in worker.specs].count("verifier") == 2
    verifier_prompts = [spec.prompt for spec in worker.specs if spec.role == "verifier"]
    assert '"id":"first"' in verifier_prompts[0]
    assert '"id":"second"' not in verifier_prompts[0]
    assert '"id":"second"' in verifier_prompts[1]
    assert '"id":"first"' not in verifier_prompts[1]
    selection = result.structured_output["orchestrator_selection"]
    assert selection["reason"] == "all_branches_passed_combination"
    assert selection["combination_required"] is True
    assert "All passing branches retained" in result.structured_output["summary"]
    assert "No branch passed" not in result.structured_output["summary"]
    events = [json.loads(line) for line in (task_dir / "progress-ledger.jsonl").read_text().splitlines()]
    assert [event["worker_result_id"] for event in events if event["event_type"] == "judgment"] == [
        "attempt-branch-1",
        "attempt-branch-2",
    ]


def test_dag_scheduler_returns_multiple_ready_and_excludes_running_or_failed() -> None:
    packet = orchestration.normalise_task_packet(
        {
            "goal": "Run a dependency graph.",
            "topology": "hybrid",
            "subtasks": [
                {"id": "a", "goal": "Independent A"},
                {"id": "b", "goal": "Independent B"},
                {"id": "c", "goal": "Depends on A", "depends_on": ["a"]},
                {"id": "d", "goal": "Independent D"},
            ],
        }
    )

    assert [item["id"] for item in orchestration.ready_subtasks(packet)] == ["a", "b", "d"]
    assert [
        item["id"]
        for item in orchestration.ready_subtasks(packet, running_ids=["a"], failed_ids=["b"])
    ] == ["d"]
    assert [
        item["id"]
        for item in orchestration.ready_subtasks(
            packet,
            completed_ids=["a"],
            running_ids=["b"],
            failed_ids=["d"],
        )
    ] == ["c"]


def test_hybrid_dependency_waves_exclude_future_criteria_from_cohort_judgment() -> None:
    packet = orchestration.normalise_task_packet(
        {
            "goal": "Complete two independent sections before the final synthesis.",
            "criteria": [
                {"id": "a", "description": "Section A is complete"},
                {"id": "b", "description": "Section B is complete"},
                {"id": "c", "description": "Final synthesis is complete"},
            ],
            "operation": "read",
            "topology": "hybrid",
            "parallelism": 2,
            "subtasks": [
                {"id": "a-task", "goal": "Complete A", "criteria_ids": ["a"]},
                {"id": "b-task", "goal": "Complete B", "criteria_ids": ["b"]},
                {
                    "id": "c-task",
                    "goal": "Synthesize A and B",
                    "depends_on": ["a-task", "b-task"],
                    "criteria_ids": ["c"],
                },
            ],
        }
    )
    first_ledger = {
        "subtasks": {
            "a-task": {"status": "pending"},
            "b-task": {"status": "pending"},
            "c-task": {"status": "pending"},
        }
    }
    _prompts, first_ids, first_scopes = ojw_controller._v3_subtask_prompts(
        packet, first_ledger
    )
    second_ledger = {
        "subtasks": {
            "a-task": {"status": "completed"},
            "b-task": {"status": "completed"},
            "c-task": {"status": "pending"},
        }
    }
    _prompts, second_ids, second_scopes = ojw_controller._v3_subtask_prompts(
        packet, second_ledger
    )

    assert first_ids == ["a-task", "b-task"]
    assert [
        item["id"] for item in ojw_controller._v3_cohort_criteria(packet, first_scopes)
    ] == ["a", "b"]
    assert second_ids == ["c-task"]
    assert [
        item["id"] for item in ojw_controller._v3_cohort_criteria(packet, second_scopes)
    ] == ["c"]


def _controller_task(tmp_path: Path, monkeypatch) -> tuple[Path, dict]:
    tasks = tmp_path / "tasks"
    task_dir = tasks / "task"
    task_dir.mkdir(parents=True)
    packet = {
        "goal": "Return one bounded serial result.",
        "criteria": [{"id": "correct", "description": "Result is correct", "required": True}],
        "operation": "read",
        "topology": "sequential",
        "subtasks": [],
    }
    (task_dir / "manifest.json").write_text(
        json.dumps({"task_id": "task", "protocol_version": 3, "plan_number": 1}),
        encoding="utf-8",
    )
    (task_dir / "task-packet.json").write_text(json.dumps(packet), encoding="utf-8")
    ojw_controller.CoordinationLog(task_dir, "task").initialize(prompt_hash="test")
    monkeypatch.setattr(ojw_controller, "TASKS_DIR", tasks)
    monkeypatch.setattr(ojw_controller, "QUEUE_LOCK", tmp_path / ".queue.lock")
    monkeypatch.setattr(ojw_controller, "LEASES_DIR", tmp_path / "leases")
    route = {
        "task_kind": "research",
        "base_task_kind": "research",
        "model": "gpt-5.6-terra",
        "effort": "medium",
        "parallelism": 1,
        "topology": "sequential",
        "permission_scope": "read_only",
        "allowed_now": True,
        "future_gate": "none",
        "verifier": "independent_evidence_judge",
        "rationale": "test",
        "validated_ultra": False,
        "project_cwd": str(tmp_path),
        "worker_allowed": True,
        "write_intent": False,
        "proposal_eligible": False,
        "registered_verifier": False,
        "verification_level": "independent_evidence_review",
    }
    return task_dir, route


def test_serial_substantive_return_creates_exactly_one_judgment_event(
    tmp_path: Path, monkeypatch
) -> None:
    task_dir, route = _controller_task(tmp_path, monkeypatch)

    class SubstantiveWorker:
        def __init__(self) -> None:
            self.specs = []

        def run(self, spec):
            self.specs.append(spec)
            if spec.role == "worker":
                return _worker_result(
                    spec.route_id,
                    {"status": "completed", "summary": "bounded result", "needs_user": False},
                )
            return _worker_result(
                spec.route_id,
                {
                    "verdict": "pass",
                    "criteria": [
                        {
                            "id": "correct",
                            "verdict": "pass",
                            "evidence": ["bounded evidence"],
                            "feedback": "",
                        }
                    ],
                    "feedback": "",
                    "evidence": ["bounded evidence"],
                    "new_information": [],
                    "actionable_blocker": None,
                    "uncertainty": "low",
                },
            )

    worker = SubstantiveWorker()
    assert ojw_controller._run_v3_execution(
        task_id="task",
        task_dir=task_dir,
        prompt="Return one bounded serial result.",
        route=route,
        worker=worker,
        coordination=ojw_controller.CoordinationLog(task_dir, "task"),
        model_invocations=[],
        provider_advisory="",
        copilot_config=None,
    ) == 0

    events = [
        json.loads(line)
        for line in (task_dir / "progress-ledger.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    result_ids = [event["worker_result_id"] for event in events if event["event_type"] == "worker_result"]
    judgments = [event for event in events if event["event_type"] == "judgment"]
    assert len(result_ids) == 1
    assert [event["worker_result_id"] for event in judgments] == result_ids
    assert [spec.role for spec in worker.specs] == ["worker", "verifier"]


def test_sequential_subtasks_are_judged_only_against_their_owned_criteria(
    tmp_path: Path, monkeypatch
) -> None:
    task_dir, route = _controller_task(tmp_path, monkeypatch)
    packet = {
        "goal": "Complete two dependent sections.",
        "criteria": [
            {"id": "first", "description": "First section is complete", "required": True},
            {"id": "second", "description": "Second section is complete", "required": True},
        ],
        "operation": "read",
        "topology": "sequential",
        "subtasks": [
            {
                "id": "first-step",
                "goal": "Complete the first section.",
                "criteria_ids": ["first"],
            },
            {
                "id": "second-step",
                "goal": "Complete the second section.",
                "depends_on": ["first-step"],
                "criteria_ids": ["second"],
            },
        ],
    }
    (task_dir / "task-packet.json").write_text(json.dumps(packet), encoding="utf-8")
    judged_criteria: list[list[str]] = []

    class SequentialWorker:
        def run(self, spec):
            return _worker_result(
                spec.route_id,
                {"status": "completed", "summary": spec.route_id, "needs_user": False},
            )

    def judge_only_owned(*_args, **kwargs):
        criteria = kwargs["criteria"]
        judged_criteria.append([item["id"] for item in criteria])
        return (
            {
                "judgment_id": f"judgment-{len(judged_criteria)}",
                "verdict": "pass",
                "criteria": [
                    {
                        "id": item["id"],
                        "verdict": "pass",
                        "evidence": [item["id"]],
                        "feedback": "",
                        "required": item.get("required") is not False,
                    }
                    for item in criteria
                ],
                "feedback": "",
                "evidence": [],
                "new_information": [],
                "actionable_blocker": None,
                "blocker_narrowed": False,
                "uncertainty": "low",
            },
            [],
        )

    monkeypatch.setattr(ojw_controller, "_run_judgment_panel", judge_only_owned)

    assert ojw_controller._run_v3_execution(
        task_id="task",
        task_dir=task_dir,
        prompt=packet["goal"],
        route=route,
        worker=SequentialWorker(),
        coordination=ojw_controller.CoordinationLog(task_dir, "task"),
        model_invocations=[],
        provider_advisory="",
        copilot_config=None,
    ) == 0

    assert judged_criteria == [["first"], ["second"]]
    assert json.loads((task_dir / "result.json").read_text(encoding="utf-8"))["status"] == (
        "awaiting_orchestrator"
    )


def test_empty_infrastructure_failure_returns_to_parent_without_retry_or_judge(
    tmp_path: Path, monkeypatch
) -> None:
    task_dir, route = _controller_task(tmp_path, monkeypatch)

    class EmptyInfrastructureWorker:
        def __init__(self) -> None:
            self.specs = []

        def run(self, spec):
            self.specs.append(spec)
            return _worker_result(spec.route_id, {}, status="failed")

    worker = EmptyInfrastructureWorker()
    assert ojw_controller._run_v3_execution(
        task_id="task",
        task_dir=task_dir,
        prompt="Return one bounded serial result.",
        route=route,
        worker=worker,
        coordination=ojw_controller.CoordinationLog(task_dir, "task"),
        model_invocations=[],
        provider_advisory="",
        copilot_config=None,
    ) == 0

    events = [
        json.loads(line)
        for line in (task_dir / "progress-ledger.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    result_ids = [event["worker_result_id"] for event in events if event["event_type"] == "worker_result"]
    judgment_ids = [event["worker_result_id"] for event in events if event["event_type"] == "judgment"]
    assert len(result_ids) == 1
    assert judgment_ids == []
    assert len(worker.specs) == 1
    assert all(spec.role == "worker" for spec in worker.specs)


def test_runtime_installer_includes_v3_module_and_four_schemas() -> None:
    required = {
        "scripts/orchestration.py",
        "config/schemas/task-packet.schema.json",
        "config/schemas/task-ledger.schema.json",
        "config/schemas/progress-event.schema.json",
        "config/schemas/judge-result.schema.json",
    }
    assert required <= set(install_codex_hooks.RUNTIME_FILES)


def test_task_ledger_schema_covers_every_controller_emitted_field_and_status() -> None:
    schema = json.loads(
        (ojw_controller.ROOT / "config" / "schemas" / "task-ledger.schema.json").read_text(
            encoding="utf-8"
        )
    )
    ledger = orchestration.initial_task_ledger(
        orchestration.normalise_task_packet(_packet("sequential")),
        task_id="task",
        root_task_id="task",
    )
    emitted = {
        **ledger,
        "status": "returned_to_parent",
        "final_submission_count": 1,
    }

    assert set(schema["required"]) <= set(emitted)
    assert set(emitted) <= set(schema["properties"])
    assert emitted["status"] in schema["properties"]["status"]["enum"]
    assert schema["properties"]["final_submission_count"] == {
        "type": "integer",
        "minimum": 0,
    }


def test_every_v3_runtime_file_entry_exists() -> None:
    missing = [
        relative
        for relative in install_codex_hooks.RUNTIME_FILES
        if not (install_codex_hooks.SOURCE_ROOT / relative).is_file()
    ]
    assert missing == []


def _final_write_task(
    tmp_path: Path,
    monkeypatch,
    *,
    status: str = "awaiting_orchestrator",
    combination_required: bool = False,
    candidate_ids: tuple[str, ...] = ("route-1", "route-2"),
    registered_verifier: bool = False,
) -> tuple[Path, Path]:
    workspace = tmp_path / "AI"
    project = workspace / "project"
    project.mkdir(parents=True)
    (project / "AGENTS.md").write_text("# Project instructions\n", encoding="utf-8")
    (project / "feature.py").write_text("live = True\n", encoding="utf-8")
    tasks = tmp_path / "runtime" / "tasks"
    task_dir = tasks / FINAL_TASK_ID
    task_dir.mkdir(parents=True)
    packet = orchestration.normalise_task_packet(
        {
            "goal": "Stage the accepted feature proposal.",
            "criteria": [
                {"id": "correct", "description": "Feature proposal is correct", "required": True}
            ],
            "operation": "propose-write",
            "topology": "parallel_section" if combination_required else "parallel_alternatives",
            "subtasks": [],
        }
    )
    manifest = {
        "task_id": FINAL_TASK_ID,
        "protocol_version": 3,
        "plan_number": 1,
        "operation": "propose-write",
        "status": status,
    }
    route = {
        "task_kind": "implementation",
        "base_task_kind": "implementation",
        "model": "gpt-5.6-terra",
        "effort": "medium",
        "parallelism": 2,
        "topology": packet["topology"],
        "permission_scope": "workspace_write",
        "allowed_now": True,
        "future_gate": "parent_review_and_apply",
        "verifier": "registered_project_verifier"
        if registered_verifier
        else "independent_evidence_judge",
        "rationale": "test",
        "validated_ultra": False,
        "project_cwd": str(project),
        "worker_allowed": True,
        "write_intent": True,
        "proposal_eligible": True,
        "registered_verifier": registered_verifier,
        "verification_level": "registered_verifier"
        if registered_verifier
        else "independent_review",
        "criteria": packet["criteria"],
    }
    candidates = [
        {
            "route_id": route_id,
            "summary": f"Passing candidate {route_id}",
            "output": {"summary": f"Passing candidate {route_id}"},
            "judge_feedback": "",
            "judge_evidence": [f"{route_id}-judgment.json"],
            "proposal_overlay": f"overlay-{route_id}",
        }
        for route_id in candidate_ids
    ]
    result = {
        "status": status,
        "judgment": {"verdict": "pass"},
        "output": {
            "summary": "Passing source candidates.",
            "evidence": ["source-judgment.json"],
            "orchestrator_selection": {
                "required": bool(candidates),
                "combination_required": combination_required,
                "candidates": candidates,
            },
        },
    }
    ledger = orchestration.initial_task_ledger(
        packet,
        task_id=FINAL_TASK_ID,
        root_task_id=FINAL_TASK_ID,
    )
    ledger.update(status=status, current_task_id=FINAL_TASK_ID)
    for name, payload in (
        ("manifest.json", manifest),
        ("task-packet.json", packet),
        ("route.json", route),
        ("result.json", result),
        ("task-ledger.json", ledger),
    ):
        (task_dir / name).write_text(json.dumps(payload), encoding="utf-8")
    ojw_controller.CoordinationLog(task_dir, FINAL_TASK_ID).initialize(prompt_hash="test")
    for index, candidate in enumerate(candidates, 1):
        tools = ojw_controller.VirtualProjectTools(
            project,
            task_dir / candidate["proposal_overlay"],
            writable=True,
        )
        response = tools.call(
            "stage_file",
            {"path": "feature.py", "content": f"candidate = {index}\n"},
        )
        assert response["success"] is True
    monkeypatch.setattr(ojw_controller, "TASKS_DIR", tasks)
    monkeypatch.setattr(ojw_controller, "WORKSPACE_ROOT", workspace)
    monkeypatch.setattr(ojw_controller, "QUEUE_LOCK", tmp_path / ".queue.lock")
    monkeypatch.setattr(ojw_controller, "LEASES_DIR", tmp_path / "leases")
    return task_dir, project


def _passing_final_panel(captured: dict):
    def run(*_args, **kwargs):
        captured.update(kwargs)
        return (
            {
                "judgment_id": "final-pass",
                "verdict": "pass",
                "criteria": [],
                "feedback": "",
                "evidence": ["final evidence"],
                "new_information": [],
                "actionable_blocker": None,
                "blocker_narrowed": False,
                "uncertainty": "low",
            },
            [],
        )

    return run


def test_judge_final_selects_exactly_one_existing_passing_overlay(
    tmp_path: Path, monkeypatch
) -> None:
    task_dir, project = _final_write_task(tmp_path, monkeypatch)
    captured: dict = {}
    monkeypatch.setattr(ojw_controller, "_run_judgment_panel", _passing_final_panel(captured))

    assert ojw_controller.judge_final(
        FINAL_TASK_ID,
        json.dumps({"summary": "Select candidate two.", "selected_route_id": "route-2"}),
    ) == 0

    result = json.loads((task_dir / "result.json").read_text(encoding="utf-8"))
    assert result["status"] == "proposal_ready"
    assert result["proposal"]["proposal_mode"] == "selection"
    assert result["proposal"]["source_route_ids"] == ["route-2"]
    assert result["proposal"]["overlay"] == "overlay-route-2"
    assert project.joinpath("feature.py").read_text(encoding="utf-8") == "live = True\n"
    assert captured["overlay_dir"] == task_dir / "overlay-route-2"


def test_judge_final_combination_stages_a_distinct_verified_overlay_without_live_edits(
    tmp_path: Path, monkeypatch
) -> None:
    task_dir, project = _final_write_task(
        tmp_path,
        monkeypatch,
        combination_required=True,
        registered_verifier=True,
    )
    captured: dict = {}
    monkeypatch.setattr(ojw_controller, "_run_judgment_panel", _passing_final_panel(captured))
    monkeypatch.setattr(
        ojw_controller,
        "registered_verifier",
        lambda _project: {"command": ["python3", "-m", "pytest", "-q"]},
    )
    monkeypatch.setattr(
        ojw_controller,
        "_run_registered_verifier_deterministically",
        lambda *_args: {"status": "passed", "evidence": ["registered verifier passed"]},
    )

    assert ojw_controller.judge_final(
        FINAL_TASK_ID,
        json.dumps(
            {
                "summary": "Combine both passing branches.",
                "source_route_ids": ["route-1", "route-2"],
                "proposed_files": [
                    {"path": "feature.py", "content": "combined = True\n"},
                    {"path": "combined.py", "content": "sources = 2\n"},
                ],
                "tests": ["registered verifier passed"],
            }
        ),
    ) == 0

    result = json.loads((task_dir / "result.json").read_text(encoding="utf-8"))
    overlay = task_dir / result["proposal"]["overlay"]
    assert result["status"] == "proposal_ready"
    assert result["proposal"]["proposal_mode"] == "combination"
    assert result["proposal"]["source_route_ids"] == ["route-1", "route-2"]
    assert overlay.name == "overlay-final-1"
    assert overlay.name not in {"overlay-route-1", "overlay-route-2"}
    assert overlay.joinpath("feature.py").read_text(encoding="utf-8") == "combined = True\n"
    assert project.joinpath("feature.py").read_text(encoding="utf-8") == "live = True\n"
    assert not project.joinpath("combined.py").exists()
    assert captured["result_payload"]["output"]["changed_files"] == [
        "combined.py",
        "feature.py",
    ]
    assert captured["deterministic_evidence"]["status"] == "passed"
    assert captured["result_payload"]["controller_evidence"]["deterministic_verifier"] == (
        captured["deterministic_evidence"]
    )


def test_judge_final_write_fallback_stages_a_fresh_parent_proposal(
    tmp_path: Path, monkeypatch
) -> None:
    task_dir, project = _final_write_task(
        tmp_path,
        monkeypatch,
        status="orchestrator_fallback_required",
        candidate_ids=(),
    )
    captured: dict = {}
    monkeypatch.setattr(ojw_controller, "_run_judgment_panel", _passing_final_panel(captured))

    assert ojw_controller.judge_final(
        FINAL_TASK_ID,
        json.dumps(
            {
                "summary": "Fresh bounded parent fallback.",
                "proposed_files": [
                    {"path": "feature.py", "content": "fallback = True\n"},
                ],
            }
        ),
    ) == 0

    result = json.loads((task_dir / "result.json").read_text(encoding="utf-8"))
    overlay = task_dir / result["proposal"]["overlay"]
    assert result["status"] == "proposal_ready"
    assert result["proposal"]["proposal_mode"] == "fallback"
    assert result["proposal"]["source_route_ids"] == []
    assert overlay.name == "overlay-final-1"
    assert overlay.joinpath("feature.py").read_text(encoding="utf-8") == "fallback = True\n"
    assert project.joinpath("feature.py").read_text(encoding="utf-8") == "live = True\n"
    assert captured["result_payload"]["output"]["proposal_mode"] == "fallback"


def test_judge_final_rejects_a_fallback_path_through_a_symlinked_live_parent(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    _task_dir, project = _final_write_task(
        tmp_path,
        monkeypatch,
        status="orchestrator_fallback_required",
        candidate_ids=(),
    )
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / "target.py"
    target.write_text("outside = True\n", encoding="utf-8")
    (project / "linked").symlink_to(outside, target_is_directory=True)
    monkeypatch.setattr(
        ojw_controller,
        "_run_judgment_panel",
        lambda *_args, **_kwargs: pytest.fail("escaping proposal reached final judgment"),
    )

    assert ojw_controller.judge_final(
        FINAL_TASK_ID,
        json.dumps(
            {
                "summary": "Attempt an escaping fallback.",
                "proposed_files": [
                    {"path": "linked/target.py", "content": "escaped = True\n"},
                ],
            }
        ),
    ) == 2

    assert json.loads(capsys.readouterr().out)["reason"] == "final_proposal_stage_denied"
    assert target.read_text(encoding="utf-8") == "outside = True\n"


def test_judge_final_vetoes_a_legacy_overlay_with_a_symlinked_live_parent(
    tmp_path: Path, monkeypatch
) -> None:
    task_dir, project = _final_write_task(
        tmp_path,
        monkeypatch,
        candidate_ids=("route-1",),
    )
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / "target.py"
    target.write_text("outside = True\n", encoding="utf-8")
    (project / "linked").symlink_to(outside, target_is_directory=True)
    legacy_overlay = task_dir / "overlay-legacy"
    (legacy_overlay / "linked").mkdir(parents=True)
    (legacy_overlay / "linked" / "target.py").write_text(
        "escaped = True\n", encoding="utf-8"
    )
    (task_dir / "overlay-legacy-base.json").write_text(
        json.dumps(
            {
                "files": {
                    "linked/target.py": {
                        "exists": True,
                        "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
                        "mode": target.stat().st_mode & 0o777,
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    result = json.loads((task_dir / "result.json").read_text(encoding="utf-8"))
    result["output"]["orchestrator_selection"]["candidates"][0][
        "proposal_overlay"
    ] = legacy_overlay.name
    (task_dir / "result.json").write_text(json.dumps(result), encoding="utf-8")
    captured: dict = {}
    monkeypatch.setattr(ojw_controller, "_run_judgment_panel", _passing_final_panel(captured))

    assert ojw_controller.judge_final(
        FINAL_TASK_ID,
        json.dumps({"summary": "Select the legacy proposal.", "selected_route_id": "route-1"}),
    ) == 1

    rejected = json.loads((task_dir / "result.json").read_text(encoding="utf-8"))
    assert captured["deterministic_evidence"]["status"] == "failed"
    assert rejected["final_judgment"]["verdict"] == "fail"
    assert rejected["status"] == "awaiting_orchestrator"
    assert target.read_text(encoding="utf-8") == "outside = True\n"


def test_judge_final_rejects_replacement_of_the_stored_project_root_with_a_symlink(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    _task_dir, project = _final_write_task(
        tmp_path,
        monkeypatch,
        candidate_ids=("route-1",),
    )
    original = project.with_name("project-original")
    project.rename(original)
    outside = tmp_path / "outside-project"
    outside.mkdir()
    outside_feature = outside / "feature.py"
    outside_feature.write_text("live = True\n", encoding="utf-8")
    outside_feature.chmod((original / "feature.py").stat().st_mode & 0o777)
    project.symlink_to(outside, target_is_directory=True)
    monkeypatch.setattr(
        ojw_controller,
        "_run_judgment_panel",
        lambda *_args, **_kwargs: pytest.fail("swapped project root reached final judgment"),
    )

    assert ojw_controller.judge_final(
        FINAL_TASK_ID,
        json.dumps({"summary": "Select candidate one.", "selected_route_id": "route-1"}),
    ) == 2

    assert json.loads(capsys.readouterr().out)["reason"] == "final_project_boundary_changed"
    assert outside_feature.read_text(encoding="utf-8") == "live = True\n"


@pytest.mark.parametrize(
    ("status", "combination_required", "candidate_ids", "expected_reason"),
    [
        ("awaiting_orchestrator", True, ("route-1", "route-2"), "combined_proposal_required"),
        ("orchestrator_fallback_required", False, (), "fallback_proposal_required"),
    ],
)
def test_judge_final_write_combination_and_fallback_require_fresh_payloads(
    tmp_path: Path,
    monkeypatch,
    capsys,
    status: str,
    combination_required: bool,
    candidate_ids: tuple[str, ...],
    expected_reason: str,
) -> None:
    _final_write_task(
        tmp_path,
        monkeypatch,
        status=status,
        combination_required=combination_required,
        candidate_ids=candidate_ids,
    )

    assert (
        ojw_controller.judge_final(
            FINAL_TASK_ID, json.dumps({"summary": "Incomplete final."})
        )
        == 2
    )
    assert json.loads(capsys.readouterr().out)["reason"] == expected_reason


def test_sequential_write_subtasks_retain_overlay_lineage_through_judge_final(
    tmp_path: Path, monkeypatch
) -> None:
    task_dir, project = _final_write_task(
        tmp_path,
        monkeypatch,
        candidate_ids=(),
    )
    packet = orchestration.normalise_task_packet(
        {
            "goal": "Complete two dependent write sections and combine them.",
            "criteria": [
                {"id": "first", "description": "First write section passes", "required": True},
                {"id": "second", "description": "Second write section passes", "required": True},
            ],
            "operation": "propose-write",
            "topology": "sequential",
            "subtasks": [
                {"id": "first-step", "goal": "Stage the first section.", "criteria_ids": ["first"]},
                {
                    "id": "second-step",
                    "goal": "Stage the second section.",
                    "depends_on": ["first-step"],
                    "criteria_ids": ["second"],
                },
            ],
        }
    )
    manifest = json.loads((task_dir / "manifest.json").read_text(encoding="utf-8"))
    manifest["status"] = "queued"
    route = json.loads((task_dir / "route.json").read_text(encoding="utf-8"))
    route.update(topology="sequential", parallelism=1, criteria=packet["criteria"])
    ledger = orchestration.initial_task_ledger(
        packet,
        task_id=FINAL_TASK_ID,
        root_task_id=FINAL_TASK_ID,
    )
    for name, payload in (
        ("manifest.json", manifest),
        ("task-packet.json", packet),
        ("route.json", route),
        ("task-ledger.json", ledger),
    ):
        (task_dir / name).write_text(json.dumps(payload), encoding="utf-8")

    class SequentialWriteWorker:
        def __init__(self) -> None:
            self.worker_count = 0
            self.specs = []

        def run(self, spec):
            self.specs.append(spec)
            if spec.role == "worker":
                self.worker_count += 1
                assert spec.overlay_dir is not None
                tools = ojw_controller.VirtualProjectTools(
                    project,
                    spec.overlay_dir,
                    writable=True,
                )
                response = tools.call(
                    "stage_file",
                    {
                        "path": f"section-{self.worker_count}.py",
                        "content": f"section = {self.worker_count}\n",
                    },
                )
                assert response["success"] is True
                return _worker_result(
                    spec.route_id,
                    {
                        "status": "completed",
                        "summary": f"Completed section {self.worker_count}",
                        "needs_user": False,
                    },
                )
            judged_ids = [
                criterion_id
                for criterion_id in ("first", "second")
                if f'"id":"{criterion_id}"' in spec.prompt
            ]
            return _worker_result(
                spec.route_id,
                {
                    "verdict": "pass",
                    "criteria": [
                        {
                            "id": criterion_id,
                            "verdict": "pass",
                            "evidence": [f"{criterion_id} overlay"],
                        }
                        for criterion_id in judged_ids
                    ],
                    "feedback": "",
                    "evidence": ["overlay inspected"],
                    "new_information": [],
                    "actionable_blocker": None,
                    "blocker_narrowed": False,
                    "uncertainty": "low",
                },
            )

    worker = SequentialWriteWorker()
    assert ojw_controller._run_v3_execution(
        task_id=FINAL_TASK_ID,
        task_dir=task_dir,
        prompt=packet["goal"],
        route=route,
        worker=worker,
        coordination=ojw_controller.CoordinationLog(task_dir, FINAL_TASK_ID),
        model_invocations=[],
        provider_advisory="",
        copilot_config=None,
    ) == 0

    awaiting = json.loads((task_dir / "result.json").read_text(encoding="utf-8"))
    selection = awaiting["output"]["orchestrator_selection"]
    assert awaiting["status"] == "awaiting_orchestrator"
    assert selection["combination_required"] is True
    assert len(selection["candidates"]) == 2
    assert all(
        (task_dir / candidate["proposal_overlay"]).is_dir()
        for candidate in selection["candidates"]
    )
    source_route_ids = [candidate["route_id"] for candidate in selection["candidates"]]

    assert ojw_controller.judge_final(
        FINAL_TASK_ID,
        json.dumps(
            {
                "summary": "Combine both completed sections.",
                "source_route_ids": source_route_ids,
                "proposed_files": [
                    {"path": "combined.py", "content": "sections = [1, 2]\n"},
                ],
            }
        ),
        worker=worker,
    ) == 0

    final = json.loads((task_dir / "result.json").read_text(encoding="utf-8"))
    assert final["status"] == "proposal_ready"
    assert final["proposal"]["proposal_mode"] == "combination"
    assert final["proposal"]["source_route_ids"] == source_route_ids
    assert worker.specs[-1].role == "verifier"
    assert worker.specs[-1].dynamic_tools_enabled is False
    assert not project.joinpath("combined.py").exists()


def test_cli_accepts_packet_stdin_and_judge_final_without_launching_a_model(
    tmp_path: Path, monkeypatch
) -> None:
    dispatched: dict = {}

    def fake_dispatch(cwd, prompt, **kwargs):
        dispatched.update(cwd=cwd, prompt=prompt, **kwargs)
        return 0

    monkeypatch.setattr(ojw_controller, "dispatch_explicit", fake_dispatch)
    monkeypatch.setattr(
        sys,
        "argv",
        ["ojw_controller.py", "dispatch", "--cwd", str(tmp_path), "--packet-stdin"],
    )
    monkeypatch.setattr(ojw_controller.sys, "stdin", io.StringIO(json.dumps(_packet())))
    assert ojw_controller.main() == 0
    assert dispatched["packet"]["topology"] == "hybrid"
    assert dispatched["prompt"] == "Compare and implement bounded approaches."

    final_calls: dict = {}
    monkeypatch.setattr(
        ojw_controller,
        "judge_final",
        lambda task_id, raw: final_calls.update(task_id=task_id, raw=raw) or 0,
    )
    monkeypatch.setattr(sys, "argv", ["ojw_controller.py", "judge-final", "task"])
    monkeypatch.setattr(ojw_controller.sys, "stdin", io.StringIO('{"summary":"combined"}'))
    assert ojw_controller.main() == 0
    assert final_calls == {"task_id": "task", "raw": '{"summary":"combined"}'}
