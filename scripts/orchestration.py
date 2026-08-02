#!/usr/bin/env python3
"""Pure OJW v3 scheduling, progress, retry, and judgment helpers."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any

PROTOCOL_VERSION = 3
EFFORT_ORDER = ("low", "medium", "high", "xhigh", "max", "ultra")
CAPABILITY_NAMES = frozenset(
    {
        "bounded_project_read",
        "proposal_staging",
        "registered_project_verifier",
        "external_web_read",
        "sqlite_query",
        "shell_execution",
    }
)


class Topology(str, Enum):
    SEQUENTIAL = "sequential"
    PARALLEL_SECTION = "parallel_section"
    PARALLEL_ALTERNATIVES = "parallel_alternatives"
    HYBRID = "hybrid"


@dataclass(frozen=True)
class RetryPolicy:
    max_plans: int = 3
    max_cohorts_per_plan: int = 4
    no_progress_replan_after: int = 3
    max_total_cohorts: int = 12
    same_route_infrastructure_retries: int = 1


@dataclass(frozen=True)
class RetryState:
    plan_number: int = 1
    cohort_in_plan: int = 0
    total_cohorts: int = 0
    consecutive_no_progress: int = 0
    infrastructure_failures: int = 0
    last_blocker_fingerprint: str = ""
    same_blocker_count: int = 0


DEFAULT_RETRY_POLICY = RetryPolicy()


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _clean_strings(values: Any, *, limit: int = 200) -> list[str]:
    if not isinstance(values, list):
        return []
    cleaned: list[str] = []
    for value in values:
        if isinstance(value, str) and value.strip():
            cleaned.append(value.strip()[:limit])
    return cleaned


def _normalise_required_capabilities(values: Any) -> list[str]:
    if values is None:
        return []
    if not isinstance(values, list):
        raise ValueError("required_capabilities must be an array")
    capabilities: list[str] = []
    seen: set[str] = set()
    for value in values:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("required capability must be a non-empty string")
        capability = value.strip()
        if capability not in CAPABILITY_NAMES:
            raise ValueError(f"unknown required capability: {capability}")
        if capability not in seen:
            seen.add(capability)
            capabilities.append(capability)
    return capabilities


def _normalise_criteria(values: Any) -> list[dict[str, Any]]:
    if not isinstance(values, list):
        values = []
    criteria: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, value in enumerate(values, 1):
        if isinstance(value, str):
            criterion_id = f"criterion-{index}"
            description = value.strip()
            required = True
        elif isinstance(value, dict):
            criterion_id = str(value.get("id") or f"criterion-{index}").strip()
            description = str(value.get("description") or value.get("criterion") or "").strip()
            required = value.get("required") is not False
        else:
            continue
        if not criterion_id or not description or criterion_id in seen:
            continue
        seen.add(criterion_id)
        criteria.append(
            {"id": criterion_id[:80], "description": description[:500], "required": required}
        )
    return criteria


def _normalise_subtasks(values: Any, criteria_ids: list[str]) -> list[dict[str, Any]]:
    if not isinstance(values, list):
        return []
    subtasks: list[dict[str, Any]] = []
    seen: set[str] = set()
    known_criteria = set(criteria_ids)
    for index, value in enumerate(values, 1):
        if not isinstance(value, dict):
            continue
        subtask_id = str(value.get("id") or f"subtask-{index}").strip()[:80]
        goal = str(value.get("goal") or value.get("description") or "").strip()[:1000]
        if not subtask_id or not goal or subtask_id in seen:
            continue
        seen.add(subtask_id)
        if "criteria_ids" in value:
            raw_criterion_ids = value.get("criteria_ids")
            if not isinstance(raw_criterion_ids, list) or not raw_criterion_ids:
                raise ValueError(f"subtask {subtask_id} criteria_ids must not be empty")
            cleaned_criterion_ids = _clean_strings(raw_criterion_ids, limit=80)
            if len(cleaned_criterion_ids) != len(raw_criterion_ids):
                raise ValueError(f"subtask {subtask_id} criteria_ids must contain strings")
            unknown = [
                criterion_id
                for criterion_id in cleaned_criterion_ids
                if criterion_id not in known_criteria
            ]
            if unknown:
                raise ValueError(
                    f"subtask {subtask_id} references unknown criterion: {unknown[0]}"
                )
            criterion_ids = list(dict.fromkeys(cleaned_criterion_ids))
        else:
            criterion_ids = list(criteria_ids)
        subtasks.append(
            {
                "id": subtask_id,
                "goal": goal,
                "depends_on": _clean_strings(value.get("depends_on"), limit=80),
                "criteria_ids": criterion_ids,
                "output_contract": str(value.get("output_contract") or "structured result")[
                    :500
                ],
            }
        )
    valid_ids = {item["id"] for item in subtasks}
    for item in subtasks:
        item["depends_on"] = [
            dep for dep in item["depends_on"] if dep in valid_ids and dep != item["id"]
        ]
    return subtasks


def _validate_acyclic_subtasks(subtasks: list[dict[str, Any]]) -> None:
    dependencies = {item["id"]: set(item.get("depends_on", [])) for item in subtasks}
    resolved: set[str] = set()
    while len(resolved) < len(dependencies):
        ready = {
            subtask_id
            for subtask_id, requires in dependencies.items()
            if subtask_id not in resolved and requires <= resolved
        }
        if not ready:
            raise ValueError("cyclic subtask dependencies")
        resolved.update(ready)


def normalise_task_packet(packet: dict[str, Any], *, legacy_goal: str = "") -> dict[str, Any]:
    """Return a strict, provider-neutral v3 packet from v3 or legacy input."""
    if not isinstance(packet, dict):
        raise ValueError("task packet must be an object")
    goal = str(packet.get("goal") or legacy_goal).strip()
    if not goal:
        raise ValueError("task packet goal is required")
    raw_criteria = packet.get("criteria")
    if "criteria" in packet and (
        not isinstance(raw_criteria, list) or not raw_criteria
    ):
        raise ValueError("task packet criteria must not be empty")
    criteria = _normalise_criteria(raw_criteria)
    if "criteria" in packet and len(criteria) != len(raw_criteria):
        raise ValueError("task packet criteria must be valid and unique")
    if not criteria:
        criteria = [{"id": "goal", "description": goal[:500], "required": True}]
    try:
        topology = Topology(str(packet.get("topology") or Topology.SEQUENTIAL.value))
    except ValueError as exc:
        raise ValueError("invalid task topology") from exc
    raw_parallelism = packet.get("parallelism")
    if topology is Topology.SEQUENTIAL:
        parallelism = 1
    elif isinstance(raw_parallelism, int):
        parallelism = max(2, min(raw_parallelism, 4))
    else:
        parallelism = 3
    operation = str(packet.get("operation") or "auto")
    if operation not in {"auto", "read", "propose-write"}:
        raise ValueError("invalid task operation")
    criteria_ids = [item["id"] for item in criteria]
    metadata = packet.get("metadata") if isinstance(packet.get("metadata"), dict) else {}
    worker_loop_mode = str(
        metadata.get("worker_loop_mode") or "single_action"
    )
    if worker_loop_mode not in {"single_action", "investigative"}:
        raise ValueError("invalid worker_loop_mode")
    investigative_reason = str(
        metadata.get("investigative_reason") or ""
    ).strip()
    if worker_loop_mode == "investigative" and not investigative_reason:
        raise ValueError(
            "investigative worker_loop_mode requires investigative_reason"
        )
    subtasks = _normalise_subtasks(packet.get("subtasks"), criteria_ids)
    _validate_acyclic_subtasks(subtasks)
    return {
        "protocol_version": PROTOCOL_VERSION,
        "goal": goal[:20_000],
        "criteria": criteria,
        "constraints": _clean_strings(packet.get("constraints"), limit=1000),
        "context_refs": _clean_strings(packet.get("context_refs"), limit=1000),
        "required_capabilities": _normalise_required_capabilities(
            packet.get("required_capabilities")
        ),
        "operation": operation,
        "topology": topology.value,
        "parallelism": parallelism,
        "subtasks": subtasks,
        "metadata": {
            "worker_loop_mode": worker_loop_mode,
            **(
                {"investigative_reason": investigative_reason[:1000]}
                if investigative_reason
                else {}
            ),
            **{
            str(key)[:80]: value
            for key, value in metadata.items()
            if key not in {"worker_loop_mode", "investigative_reason"}
            if isinstance(key, str)
            and isinstance(value, (str, int, float, bool, type(None), list, dict))
            },
        },
    }


normalize_task_packet = normalise_task_packet


def ready_subtasks(
    packet: dict[str, Any],
    *,
    completed_ids: Iterable[str] = (),
    running_ids: Iterable[str] = (),
    failed_ids: Iterable[str] = (),
) -> list[dict[str, Any]]:
    """Return dependency-ready subtasks in stable packet order."""
    completed = set(completed_ids)
    unavailable = set(running_ids) | set(failed_ids)
    ready: list[dict[str, Any]] = []
    for subtask in packet.get("subtasks", []):
        if not isinstance(subtask, dict):
            continue
        subtask_id = str(subtask.get("id", ""))
        dependencies = set(subtask.get("depends_on", []))
        if (
            subtask_id
            and subtask_id not in completed
            and subtask_id not in unavailable
            and dependencies <= completed
        ):
            ready.append(dict(subtask))
    return ready


def _criterion_map(judgment: dict[str, Any]) -> dict[str, dict[str, Any]]:
    mapped: dict[str, dict[str, Any]] = {}
    for item in judgment.get("criteria", []):
        if isinstance(item, dict) and isinstance(item.get("id"), str):
            mapped[item["id"]] = item
    return mapped


def _verified_fact_keys(judgment: dict[str, Any]) -> set[str]:
    facts: set[str] = set()
    for item in judgment.get("new_information", []):
        if isinstance(item, dict) and item.get("verified") is True:
            fact = str(item.get("fact") or "").strip()
            if fact:
                facts.add(fact)
    return facts


def _is_missing_context_text(value: str) -> bool:
    text = " ".join(value.lower().split())
    context_noun = any(
        noun in text for noun in ("file", "document", "path", "source", "context", "input")
    )
    parent_action = any(
        marker in text
        for marker in (
            "provide the",
            "provide those",
            "supply the",
            "supply those",
            "not found",
            "does not exist",
            "unavailable at",
            "unavailable in",
            "outside the declared",
            "outside their declared",
            "outside the bounded",
        )
    )
    return context_noun and parent_action


_PROGRESS_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "are",
        "be",
        "been",
        "can",
        "could",
        "is",
        "may",
        "might",
        "of",
        "research",
        "should",
        "that",
        "the",
        "these",
        "this",
        "those",
        "to",
        "was",
        "were",
        "would",
    }
)


def _progress_signature(value: str) -> frozenset[str]:
    if _is_missing_context_text(value):
        return frozenset({"__missing_parent_context__"})
    terms: set[str] = set()
    for raw in re.findall(r"[a-z0-9]+", value.lower()):
        if raw in _PROGRESS_STOPWORDS:
            continue
        term = raw
        if len(term) > 5 and term.endswith("ing"):
            term = term[:-3]
        elif len(term) > 4 and term.endswith("ed"):
            term = term[:-2]
        elif len(term) > 4 and term.endswith("s"):
            term = term[:-1]
        terms.add(term)
    return frozenset(terms)


def _same_progress_claim(left: str, right: str) -> bool:
    left_terms = _progress_signature(left)
    right_terms = _progress_signature(right)
    if not left_terms or not right_terms:
        return " ".join(left.lower().split()) == " ".join(right.lower().split())
    if left_terms == right_terms:
        return True
    overlap = len(left_terms & right_terms) / min(len(left_terms), len(right_terms))
    return overlap >= 0.8


def orchestrator_context_required(judgment: dict[str, Any]) -> bool:
    """Return true when retrying a worker cannot supply the judged missing input."""
    blocker = str(judgment.get("actionable_blocker") or "").strip()
    return bool(blocker) and _is_missing_context_text(blocker)


def blocker_fingerprint(judgment: dict[str, Any]) -> str:
    """Return a stable non-sensitive fingerprint for a semantic blocker."""
    blocker = str(judgment.get("actionable_blocker") or "").strip()
    if not blocker:
        return ""
    signature = _progress_signature(blocker)
    canonical = "\x1f".join(sorted(signature)) if signature else " ".join(
        blocker.casefold().split()
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def classify_progress(
    previous_judgment: dict[str, Any] | None,
    current_judgment: dict[str, Any],
) -> dict[str, Any]:
    """Apply the narrow v3 definition of semantic progress."""
    previous = previous_judgment or {}
    before = _criterion_map(previous)
    after = _criterion_map(current_judgment)
    newly_passed = sorted(
        criterion_id
        for criterion_id, item in after.items()
        if item.get("verdict") == "pass"
        and item.get("required") is not False
        and before.get(criterion_id, {}).get("verdict") != "pass"
    )
    stronger_evidence = sorted(
        criterion_id
        for criterion_id, item in after.items()
        if item.get("required") is not False
        and item.get("verdict") == "pass"
        and set(item.get("evidence", []))
        > set(before.get(criterion_id, {}).get("evidence", []))
    )
    previous_facts = _verified_fact_keys(previous)
    new_facts = sorted(
        fact
        for fact in _verified_fact_keys(current_judgment) - previous_facts
        if not any(_same_progress_claim(fact, existing) for existing in previous_facts)
    )
    old_blocker = str(previous.get("actionable_blocker") or "").strip()
    new_blocker = str(current_judgment.get("actionable_blocker") or "").strip()
    narrowed_blocker = bool(
        current_judgment.get("blocker_narrowed") is True
        and new_blocker
        and new_blocker != old_blocker
        and not _same_progress_claim(old_blocker, new_blocker)
    )
    reasons: list[str] = []
    if newly_passed:
        reasons.append("newly_passed_criterion")
    if stronger_evidence:
        reasons.append("stronger_required_evidence")
    if new_facts:
        reasons.append("verified_missing_fact")
    if narrowed_blocker:
        reasons.append("narrowed_actionable_blocker")
    return {
        "made_progress": bool(reasons),
        "reasons": reasons,
        "newly_passed_criteria": newly_passed,
        "stronger_evidence_criteria": stronger_evidence,
        "verified_new_information": new_facts,
        "narrowed_actionable_blocker": new_blocker if narrowed_blocker else None,
    }


def retry_transition(
    state: RetryState,
    *,
    verdict: str,
    made_progress: bool,
    infrastructure_failure: bool = False,
    orchestrator_input_required: bool = False,
    blocker_fingerprint: str = "",
    policy: RetryPolicy = DEFAULT_RETRY_POLICY,
) -> tuple[RetryState, str]:
    """Advance retry state without charging infrastructure failures as semantic cohorts."""
    if infrastructure_failure:
        failures = state.infrastructure_failures + 1
        updated = RetryState(**{**asdict(state), "infrastructure_failures": failures})
        if failures <= policy.same_route_infrastructure_retries:
            return updated, "retry_same_route"
        return updated, "switch_route"
    cohort = state.cohort_in_plan + 1
    total = state.total_cohorts + 1
    stalled = 0 if made_progress else state.consecutive_no_progress + 1
    same_blocker_count = 0
    last_blocker_fingerprint = ""
    if not made_progress and blocker_fingerprint:
        last_blocker_fingerprint = blocker_fingerprint
        same_blocker_count = (
            state.same_blocker_count + 1
            if state.last_blocker_fingerprint == blocker_fingerprint
            else 1
        )
    updated = RetryState(
        plan_number=state.plan_number,
        cohort_in_plan=cohort,
        total_cohorts=total,
        consecutive_no_progress=stalled,
        infrastructure_failures=0,
        last_blocker_fingerprint=last_blocker_fingerprint,
        same_blocker_count=same_blocker_count,
    )
    if orchestrator_input_required:
        return updated, "orchestrator_fallback_required"
    if verdict == "pass":
        return updated, "complete"
    if same_blocker_count >= 2:
        return updated, "orchestrator_fallback_required"
    exhausted_plan = (
        cohort >= policy.max_cohorts_per_plan
        or stalled >= policy.no_progress_replan_after
        or total >= policy.max_total_cohorts
    )
    if not exhausted_plan:
        return updated, "retry_cohort"
    if state.plan_number >= policy.max_plans or total >= policy.max_total_cohorts:
        return updated, "orchestrator_fallback_required"
    return updated, "replan_required"


def judgment_complete(worker_result_id: str, events: Iterable[dict[str, Any]]) -> bool:
    matches = [
        event
        for event in events
        if event.get("event_type") == "judgment"
        and event.get("worker_result_id") == worker_result_id
    ]
    return len(matches) == 1


def jury_trigger(
    judgment: dict[str, Any],
    *,
    deterministic_conflict: bool = False,
    final_combination: bool = False,
    explicit_ambiguity: bool = False,
) -> dict[str, Any]:
    reasons: list[str] = []
    if judgment.get("uncertainty") in {"medium", "high"}:
        reasons.append("judge_uncertainty")
    if deterministic_conflict:
        reasons.append("deterministic_semantic_conflict")
    if final_combination:
        reasons.append("final_combination")
    if explicit_ambiguity:
        reasons.append("explicit_ambiguity")
    return {"required": bool(reasons), "reasons": reasons}


def retain_pass_candidates(
    worker_results: Iterable[dict[str, Any]], judgments: Iterable[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Retain passing candidates in input order; never rank by risk-like fields."""
    judgment_by_result = {
        str(item.get("worker_result_id")): item
        for item in judgments
        if isinstance(item, dict)
    }
    retained: list[dict[str, Any]] = []
    for result in worker_results:
        result_id = str(result.get("worker_result_id") or result.get("route_id") or "")
        judgment = judgment_by_result.get(result_id, {})
        if result_id and judgment.get("verdict") == "pass":
            retained.append({"worker_result": result, "judgment": judgment})
    return retained


def aggregate_votes(
    primary: dict[str, Any],
    jurors: Iterable[dict[str, Any]],
    *,
    deterministic_veto: bool = False,
) -> dict[str, Any]:
    votes = [primary, *list(jurors)]
    valid = [item.get("verdict") for item in votes if item.get("verdict") in {"pass", "fail"}]
    if deterministic_veto:
        return {"verdict": "fail", "reason": "deterministic_verifier_veto", "votes": valid}
    passes = valid.count("pass")
    failures = valid.count("fail")
    required = len(valid) // 2 + 1
    if passes >= required and len(valid) >= 2:
        verdict = "pass"
    elif failures >= required and len(valid) >= 2:
        verdict = "fail"
    else:
        verdict = "uncertain"
    return {"verdict": verdict, "reason": "majority", "votes": valid}


def initial_task_ledger(
    packet: dict[str, Any], *, task_id: str, root_task_id: str, plan_number: int = 1
) -> dict[str, Any]:
    return {
        "protocol_version": PROTOCOL_VERSION,
        "root_task_id": root_task_id,
        "current_task_id": task_id,
        "goal": packet["goal"],
        "criteria": packet["criteria"],
        "topology": packet["topology"],
        "plan_number": plan_number,
        "max_plans": DEFAULT_RETRY_POLICY.max_plans,
        "cohort_in_plan": 0,
        "total_cohorts": 0,
        "consecutive_no_progress": 0,
        "last_blocker_fingerprint": "",
        "same_blocker_count": 0,
        "subtasks": {
            item["id"]: {"status": "pending", "depends_on": item.get("depends_on", [])}
            for item in packet.get("subtasks", [])
        },
        "status": "queued",
        "final_judgment": None,
        "final_submission_count": 0,
        "updated_at": utc_now(),
    }


def atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temp = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp, 0o600)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def append_jsonl(path: Path, event: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(event, sort_keys=True) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
