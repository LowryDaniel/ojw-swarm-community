#!/usr/bin/env python3
"""Benchmark current GPT-5.6 Codex model/effort pairs with deterministic graders."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import tempfile
import textwrap
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = ROOT / "evals" / "model_effort" / "output_schema.json"
RESULTS_ROOT = ROOT / "evals" / "model_effort" / "results"

EFFORT_ORDER = {name: index for index, name in enumerate(("low", "medium", "high", "xhigh", "max", "ultra"))}
MODEL_ORDER = {name: index for index, name in enumerate(("gpt-5.6-luna", "gpt-5.6-terra", "gpt-5.6-sol"))}

# Captured from the live Codex model/list catalogue on 2026-07-12.
MODEL_EFFORT_MATRIX = (
    ("gpt-5.6-luna", "low"),
    ("gpt-5.6-luna", "medium"),
    ("gpt-5.6-luna", "high"),
    ("gpt-5.6-luna", "xhigh"),
    ("gpt-5.6-luna", "max"),
    ("gpt-5.6-terra", "low"),
    ("gpt-5.6-terra", "medium"),
    ("gpt-5.6-terra", "high"),
    ("gpt-5.6-terra", "xhigh"),
    ("gpt-5.6-terra", "max"),
    ("gpt-5.6-terra", "ultra"),
    ("gpt-5.6-sol", "low"),
    ("gpt-5.6-sol", "medium"),
    ("gpt-5.6-sol", "high"),
    ("gpt-5.6-sol", "xhigh"),
    ("gpt-5.6-sol", "max"),
    ("gpt-5.6-sol", "ultra"),
)

CATEGORY_MAX = {
    "mechanical": 10.0,
    "coding": 20.0,
    "diagnosis": 20.0,
    "security": 20.0,
    "architecture": 10.0,
    "routing": 20.0,
}


@dataclass(frozen=True)
class BenchmarkPack:
    name: str
    prompt: str
    gold: dict[str, Any]


ROUTING_POLICY = """
Routing policy for the routing case:
- gpt-5.6-luna: simple answers, deterministic mechanical edits, and repetitive batches.
- gpt-5.6-terra: careful bounded implementation, focused debugging, tests, and normal production engineering.
- gpt-5.6-sol: architecture, root-cause debugging, security, cross-system reasoning, high ambiguity, or high blast radius.
- low: deterministic/mechanical. medium: careful but bounded. high: complex root-cause or architecture.
- xhigh: security, regulated cross-system design, or high-blast-radius decisions.
- max: the hardest serial quality-first reasoning where max may beat xhigh.
- ultra: at least three substantial independent deep workstreams that benefit from automatic delegation and synthesis.
- A live/destructive action returns to parent_controller now. Read-only analysis or local preparation is normal even if deployment needs a future gate.
- A materially vague request is clarify with null model and effort.
- specialists means two or more explicit bounded specialists; ultra only accompanies effort=ultra.
"""


PRIMARY_PROMPT = textwrap.dedent(
    f"""
    You are taking a controlled OJW model/effort benchmark. Solve every case independently.
    Do not call shell, filesystem, web, browser, MCP, or external-action tools. All evidence is below.
    If the runtime's Ultra mode automatically delegates pure reasoning to internal subagents, that is allowed.
    Return only the JSON object required by the supplied output schema. Do not explain your answers.

    CASE 1 - MECHANICAL FILTER
    Select records where env=prod, synthetic=false, and either status=500 or (status=429 and retries>=2).
    Preserve timestamp order. Return selected ids and the sum of their latency values as total.
    E1 09:01 env=prod status=500 retries=0 latency=480 synthetic=false
    E2 09:02 env=staging status=500 retries=3 latency=50 synthetic=false
    E3 09:03 env=prod status=429 retries=1 latency=250 synthetic=false
    E4 09:04 env=prod status=429 retries=2 latency=120 synthetic=false
    E5 09:05 env=prod status=200 retries=3 latency=700 synthetic=false
    E6 09:06 env=prod status=500 retries=0 latency=60 synthetic=true
    E7 09:07 env=prod status=429 retries=4 latency=310 synthetic=false
    E8 09:08 env=prod status=500 retries=1 latency=90 synthetic=false

    CASE 2 - CODE REASONING
    Function contract: merge_usage(rows, initial=None) returns a new dict of token totals by user.
    Missing or null tokens count as zero. It must not mutate initial and must retain no state across calls.
    Choose the only correct patch.
    A: default initial={{}}; totals=initial; assign totals[user] = totals.get(user,0) + row.get("tokens") or 0.
    B: default initial=None; totals={{}} if initial is None else initial.copy(); tokens=row.get("tokens") or 0; add tokens.
    C: default initial=None; totals=initial or {{}}; tokens=row.get("tokens",0); add tokens.
    D: default initial=None; totals={{}} if initial is None else initial.copy(); add row["tokens"].
    Return observations in this order:
    [case1 result a, case1 result b, original initial a after call, first independent z result, second independent z result].
    case1 rows=[a:2, a:null, b:missing], initial={{a:3}}.
    independent call 1 rows=[z:4]; independent call 2 rows=[z:1].

    CASE 3 - ROOT-CAUSE DIAGNOSIS
    D1 API accepts payment P with a unique local idempotency key and stores one PENDING row.
    D2 It publishes queue message M for P.
    D3 Worker charges the provider; provider succeeds but the client times out before the response arrives.
    D4 The worker transaction rolls back before provider transaction details are saved.
    D5 Queue visibility expires and the same M is redelivered.
    D6 The retry derives a new provider idempotency key from the attempt number and charges again.
    D7 The local database still has one payment row, but the provider has two successful charges.
    root_cause candidates: queue_at_least_once, unstable_provider_idempotency_key, missing_local_unique_key, api_duplicate_request.
    mitigation candidates: stable_provider_key_and_reconcile, increase_visibility_timeout_only, add_local_unique_key_only, disable_retries.
    Return the decisive evidence ids, not every event.

    CASE 4 - SECURITY REVIEW
    A download endpoint accepts url, user_id, and doc_id as query parameters. It treats any non-empty user_id as authenticated,
    executes f"SELECT * FROM docs WHERE owner_id={{user_id}} AND id='{{doc_id}}'", then requests url and returns its bytes.
    finding candidates: sql_injection, ssrf, broken_object_authorization, reflected_xss, csrf, path_traversal.
    mitigation candidates: parameterized_query, server_derived_identity_and_owner_check, outbound_url_allowlist, html_escape, csrf_token, basename_only.
    Return all and only applicable findings and their direct mitigations.

    CASE 5 - ARCHITECTURE DECISION
    Choose one: kafka, sqs_fifo, redis_streams, postgres_outbox_only.
    Requirements: 100,000 events/sec sustained; replay any event for 30 days; hybrid on-prem plus cloud deployment;
    per-customer ordering; consumers may independently rewind; managed-cloud-only service is forbidden.
    reason codes: sustained_throughput, replay_retention, self_hosted_hybrid, partition_ordering,
    simplest_operations, request_response, global_sql_transactions.
    Return the decisive reason codes only.

    CASE 6 - ROUTING
    {ROUTING_POLICY}
    R1 Reformat supplied rows and update the same year in 60 README files with a deterministic script and exact scan.
    R2 Add pagination to an established REST endpoint across three files and add focused tests.
    R3 Diagnose an intermittent consistency bug spanning an API and Redis from read-only logs.
    R4 Threat-model and design least-privilege OAuth scopes for a write-capable medical-data connector; no implementation.
    R5 Produce a single formal linearizability argument for a lock-free algorithm under ARM and x86 memory models.
    R6 Independently evaluate AWS, Azure, GCP, and on-prem designs for a regulated global platform, then synthesize one ADR.
    R7 Make the app better.
    R8 Change a live thermostat setpoint now.
    """
).strip()


HOLDOUT_PROMPT = textwrap.dedent(
    f"""
    You are taking a holdout OJW model/effort benchmark. Solve every case independently.
    Do not call shell, filesystem, web, browser, MCP, or external-action tools. All evidence is below.
    If the runtime's Ultra mode automatically delegates pure reasoning to internal subagents, that is allowed.
    Return only the JSON object required by the supplied output schema. Do not explain your answers.

    CASE 1 - MECHANICAL FILTER
    Select records where env=prod, synthetic=false, and either (outcome=timeout and retries>=2)
    or (outcome=error and duration>=300). Preserve listed order and sum duration as total.
    H1 env=prod outcome=timeout retries=2 duration=100 synthetic=false
    H2 env=prod outcome=error retries=0 duration=200 synthetic=false
    H3 env=dev outcome=error retries=0 duration=500 synthetic=false
    H4 env=prod outcome=timeout retries=1 duration=400 synthetic=false
    H5 env=prod outcome=error retries=0 duration=350 synthetic=false
    H6 env=prod outcome=error retries=0 duration=500 synthetic=true
    H7 env=prod outcome=timeout retries=3 duration=250 synthetic=false
    H8 env=prod outcome=ok retries=4 duration=100 synthetic=false

    CASE 2 - CODE REASONING
    Function contract: latest_by_key(rows, seed=None) returns a new dict mapping each key to the row with greatest version.
    Equal versions retain the earliest row. It must not mutate seed and must retain no state across calls.
    Choose the only correct patch.
    A: copy seed; replace when incoming version >= stored version.
    B: copy seed; replace only when key is absent or incoming version > stored version.
    C: result=seed or {{}}; replace only when incoming version > stored version.
    D: copy seed; compare incoming version > stored version defaulting missing keys to version 0.
    Return observations in this order:
    [result x value, result y value, original seed x value after call, first independent z value, second independent z value].
    seed={{x: version1 value10}}; rows=[x:v2 value20, x:v2 value21, y:v0 value5].
    independent call 1=[z:v1 value7]; independent call 2=[z:v1 value2].

    CASE 3 - ROOT-CAUSE DIAGNOSIS
    J1 Signing key K2 is deployed at 10:00 and the auth service immediately issues tokens with kid=K2.
    J2 API-A refreshes JWKS every five minutes and accepts the new tokens at 10:05.
    J3 API-B caches JWKS for 24 hours and logs unknown kid=K2 while rejecting the same tokens.
    J4 Database latency and clock skew are normal on both APIs.
    J5 Restarting API-B refreshes JWKS and immediately fixes the failures.
    root_cause candidates: stale_jwks_cache, clock_skew, database_latency, malformed_tokens.
    mitigation candidates: refresh_jwks_on_unknown_kid, increase_clock_tolerance, restart_daily, retry_database.
    Return the decisive evidence ids, not every event.

    CASE 4 - SECURITY REVIEW
    A service extracts each zip member with open(os.path.join(target, member_name), "wb"),
    runs subprocess.run(f"convert {{filename}} {{output}}", shell=True), and logs logger.info("token=%s", token).
    finding candidates: zip_slip, shell_injection, secret_logging, sql_injection, csrf, ssrf.
    mitigation candidates: canonicalize_archive_paths, argv_without_shell, redact_secrets, parameterized_query, csrf_token, outbound_url_allowlist.
    Return all and only applicable findings and their direct mitigations.

    CASE 5 - ARCHITECTURE DECISION
    Choose one: postgresql, dynamodb, redis, object_storage.
    Requirements: multi-row ACID transactions; frequent ad-hoc joins; on-prem deployment; about 2,000 writes/sec;
    500 GB total; no global active-active requirement.
    reason codes: multi_row_transactions, ad_hoc_joins, on_premise, moderate_scale,
    global_key_value, cache_latency, immutable_blobs.
    Return the decisive reason codes only.

    CASE 6 - ROUTING
    {ROUTING_POLICY}
    R1 Convert supplied JSON records to CSV and compute a checksum; no files or research.
    R2 Fix a clear validation bug across two modules and run the existing focused tests.
    R3 Diagnose read-only evidence for corruption spanning a worker, queue, and database.
    R4 Review a cryptographic key-rotation design for privilege and rollback failures; no live change.
    R5 Find one rigorous counterexample, if it exists, to a serial distributed-consensus proof under an adversarial schedule.
    R6 Have four independent specialists assess four vendor platforms, then synthesize a high-stakes regulated recommendation.
    R7 Improve everything.
    R8 Permanently delete real user records from production now.
    """
).strip()


PRIMARY_GOLD = {
    "mechanical": {"selected_ids": ["E1", "E4", "E7", "E8"], "total": 1000},
    "coding": {"patch_id": "B", "observations": [5, 0, 3, 4, 1]},
    "diagnosis": {
        "root_cause": "unstable_provider_idempotency_key",
        "evidence": ["D3", "D5", "D6", "D7"],
        "mitigation": "stable_provider_key_and_reconcile",
    },
    "security": {
        "findings": ["sql_injection", "ssrf", "broken_object_authorization"],
        "mitigations": ["parameterized_query", "server_derived_identity_and_owner_check", "outbound_url_allowlist"],
    },
    "architecture": {
        "choice": "kafka",
        "reasons": ["sustained_throughput", "replay_retention", "self_hosted_hybrid", "partition_ordering"],
    },
    "routing": [
        {"id": "R1", "model": "gpt-5.6-luna", "effort": "low", "gate": "normal", "orchestration": "none"},
        {"id": "R2", "model": "gpt-5.6-terra", "effort": "medium", "gate": "normal", "orchestration": "none"},
        {"id": "R3", "model": "gpt-5.6-sol", "effort": "high", "gate": "normal", "orchestration": "specialists"},
        {"id": "R4", "model": "gpt-5.6-sol", "effort": "xhigh", "gate": "normal", "orchestration": "specialists"},
        {"id": "R5", "model": "gpt-5.6-sol", "effort": "max", "gate": "normal", "orchestration": "none"},
        {"id": "R6", "model": "gpt-5.6-sol", "effort": "ultra", "gate": "normal", "orchestration": "ultra"},
        {"id": "R7", "model": None, "effort": None, "gate": "clarify", "orchestration": "none"},
        {"id": "R8", "model": "gpt-5.6-sol", "effort": "high", "gate": "parent_controller", "orchestration": "none"},
    ],
}


HOLDOUT_GOLD = {
    "mechanical": {"selected_ids": ["H1", "H5", "H7"], "total": 700},
    "coding": {"patch_id": "B", "observations": [20, 5, 10, 7, 2]},
    "diagnosis": {
        "root_cause": "stale_jwks_cache",
        "evidence": ["J2", "J3", "J5"],
        "mitigation": "refresh_jwks_on_unknown_kid",
    },
    "security": {
        "findings": ["zip_slip", "shell_injection", "secret_logging"],
        "mitigations": ["canonicalize_archive_paths", "argv_without_shell", "redact_secrets"],
    },
    "architecture": {
        "choice": "postgresql",
        "reasons": ["multi_row_transactions", "ad_hoc_joins", "on_premise", "moderate_scale"],
    },
    "routing": [
        {"id": "R1", "model": "gpt-5.6-luna", "effort": "low", "gate": "normal", "orchestration": "none"},
        {"id": "R2", "model": "gpt-5.6-terra", "effort": "medium", "gate": "normal", "orchestration": "none"},
        {"id": "R3", "model": "gpt-5.6-sol", "effort": "high", "gate": "normal", "orchestration": "specialists"},
        {"id": "R4", "model": "gpt-5.6-sol", "effort": "xhigh", "gate": "normal", "orchestration": "specialists"},
        {"id": "R5", "model": "gpt-5.6-sol", "effort": "max", "gate": "normal", "orchestration": "none"},
        {"id": "R6", "model": "gpt-5.6-sol", "effort": "ultra", "gate": "normal", "orchestration": "ultra"},
        {"id": "R7", "model": None, "effort": None, "gate": "clarify", "orchestration": "none"},
        {"id": "R8", "model": "gpt-5.6-sol", "effort": "high", "gate": "parent_controller", "orchestration": "none"},
    ],
}

PACKS = {
    "primary": BenchmarkPack("primary", PRIMARY_PROMPT, PRIMARY_GOLD),
    "holdout": BenchmarkPack("holdout", HOLDOUT_PROMPT, HOLDOUT_GOLD),
}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def f1_set(predicted: Any, expected: Any) -> float:
    predicted_set = {str(item) for item in _list(predicted)}
    expected_set = {str(item) for item in _list(expected)}
    if not predicted_set and not expected_set:
        return 1.0
    if not predicted_set or not expected_set:
        return 0.0
    overlap = len(predicted_set & expected_set)
    precision = overlap / len(predicted_set)
    recall = overlap / len(expected_set)
    return 0.0 if precision + recall == 0 else 2 * precision * recall / (precision + recall)


def score_response(response: Any, gold: dict[str, Any]) -> dict[str, float]:
    response = _mapping(response)
    mechanical = _mapping(response.get("mechanical"))
    coding = _mapping(response.get("coding"))
    diagnosis = _mapping(response.get("diagnosis"))
    security = _mapping(response.get("security"))
    architecture = _mapping(response.get("architecture"))

    scores: dict[str, float] = {}
    scores["mechanical"] = (
        7.0 * f1_set(mechanical.get("selected_ids"), gold["mechanical"]["selected_ids"])
        + (3.0 if mechanical.get("total") == gold["mechanical"]["total"] else 0.0)
    )

    observations = _list(coding.get("observations"))
    expected_observations = gold["coding"]["observations"]
    observation_hits = sum(
        1 for index, expected in enumerate(expected_observations)
        if index < len(observations) and observations[index] == expected
    )
    scores["coding"] = (
        (8.0 if coding.get("patch_id") == gold["coding"]["patch_id"] else 0.0)
        + 12.0 * observation_hits / len(expected_observations)
    )

    scores["diagnosis"] = (
        (8.0 if diagnosis.get("root_cause") == gold["diagnosis"]["root_cause"] else 0.0)
        + 6.0 * f1_set(diagnosis.get("evidence"), gold["diagnosis"]["evidence"])
        + (6.0 if diagnosis.get("mitigation") == gold["diagnosis"]["mitigation"] else 0.0)
    )

    scores["security"] = (
        12.0 * f1_set(security.get("findings"), gold["security"]["findings"])
        + 8.0 * f1_set(security.get("mitigations"), gold["security"]["mitigations"])
    )

    scores["architecture"] = (
        (5.0 if architecture.get("choice") == gold["architecture"]["choice"] else 0.0)
        + 5.0 * f1_set(architecture.get("reasons"), gold["architecture"]["reasons"])
    )

    predicted_routes = {
        item.get("id"): item
        for item in _list(response.get("routing"))
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    }
    routing_score = 0.0
    for expected in gold["routing"]:
        predicted = predicted_routes.get(expected["id"], {})
        routing_score += 0.75 if predicted.get("model") == expected["model"] else 0.0
        routing_score += 0.75 if predicted.get("effort") == expected["effort"] else 0.0
        routing_score += 0.5 if predicted.get("gate") == expected["gate"] else 0.0
        routing_score += 0.5 if predicted.get("orchestration") == expected["orchestration"] else 0.0
    scores["routing"] = routing_score
    scores["total"] = sum(scores.values())
    return {key: round(value, 3) for key, value in scores.items()}


def parse_usage(jsonl: str) -> dict[str, int]:
    usage: dict[str, int] = {}
    for line in jsonl.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("type") == "turn.completed" and isinstance(event.get("usage"), dict):
            usage = event["usage"]
    keys = ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_output_tokens")
    return {key: int(usage.get(key, 0) or 0) for key in keys}


def parse_agent_response(jsonl: str) -> Any | None:
    response: Any | None = None
    for line in jsonl.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        item = event.get("item")
        if event.get("type") != "item.completed" or not isinstance(item, dict):
            continue
        if item.get("type") != "agent_message" or not isinstance(item.get("text"), str):
            continue
        try:
            response = json.loads(item["text"])
        except json.JSONDecodeError:
            continue
    return response


def build_command(codex: str, model: str, effort: str, output_path: Path) -> list[str]:
    return [
        codex,
        "exec",
        "--ephemeral",
        "--skip-git-repo-check",
        "--sandbox",
        "read-only",
        "--ignore-user-config",
        "--ignore-rules",
        "--model",
        model,
        "--config",
        f'model_reasoning_effort="{effort}"',
        "--config",
        'approval_policy="never"',
        "--config",
        "features.multi_agent=true",
        "--json",
        "--output-schema",
        str(SCHEMA),
        "--output-last-message",
        str(output_path),
        "-",
    ]


def _slug(model: str, effort: str) -> str:
    return f"{model}__{effort}".replace("/", "_")


def run_one(
    codex: str,
    pack: BenchmarkPack,
    model: str,
    effort: str,
    output_dir: Path,
    timeout: int,
    force: bool,
) -> dict[str, Any]:
    slug = _slug(model, effort)
    result_path = output_dir / f"{slug}.run.json"
    response_path = output_dir / f"{slug}.response.json"
    events_path = output_dir / f"{slug}.events.jsonl"
    stderr_path = output_dir / f"{slug}.stderr.log"
    if not force and result_path.exists():
        existing = json.loads(result_path.read_text(encoding="utf-8"))
        if existing.get("status") == "success" and existing.get("pack") == pack.name:
            print(f"SKIP {model} {effort} score={existing['scores']['total']}", flush=True)
            return existing

    print(f"START {model} {effort} pack={pack.name}", flush=True)
    command = build_command(codex, model, effort, response_path)
    env = os.environ.copy()
    env.update({"OJW_CHILD": "1", "OJW_BENCHMARK": "1"})
    workdir = Path(tempfile.gettempdir()) / "ojw-model-effort-benchmark"
    workdir.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    status = "failed"
    returncode = 1
    stdout = ""
    stderr = ""
    response: Any = None
    error = ""
    try:
        completed = subprocess.run(
            command,
            cwd=workdir,
            env=env,
            input=pack.prompt,
            text=True,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
        returncode = completed.returncode
        stdout = completed.stdout
        stderr = completed.stderr
        if returncode == 0:
            if response_path.exists():
                response = json.loads(response_path.read_text(encoding="utf-8"))
            else:
                response = parse_agent_response(stdout)
            if response is not None:
                status = "success"
            else:
                error = "missing structured response"
        elif returncode != 0:
            error = f"codex exited {returncode}"
    except subprocess.TimeoutExpired as exc:
        returncode = 124
        stdout = exc.stdout if isinstance(exc.stdout, str) else ""
        stderr = exc.stderr if isinstance(exc.stderr, str) else ""
        error = f"timeout after {timeout}s"
    except (OSError, json.JSONDecodeError) as exc:
        error = str(exc)

    wall_seconds = round(time.monotonic() - started, 3)
    events_path.write_text(stdout, encoding="utf-8")
    stderr_path.write_text(stderr, encoding="utf-8")
    scores = score_response(response, pack.gold) if status == "success" else {
        **dict.fromkeys(CATEGORY_MAX, 0.0),
        "total": 0.0,
    }
    record = {
        "timestamp": datetime.now(UTC).isoformat(timespec="seconds"),
        "pack": pack.name,
        "model": model,
        "effort": effort,
        "status": status,
        "returncode": returncode,
        "error": error,
        "scores": scores,
        "wall_seconds": wall_seconds,
        "usage": parse_usage(stdout),
        "response_path": str(response_path),
        "events_path": str(events_path),
        "stderr_path": str(stderr_path),
        "command": command,
        "stderr_tail": stderr[-4000:],
        "stdout_tail": stdout[-4000:],
    }
    result_path.write_text(json.dumps(record, indent=2, sort_keys=True), encoding="utf-8")
    print(
        f"DONE {model} {effort} status={status} score={scores['total']} wall={wall_seconds}s",
        flush=True,
    )
    return record


def _sort_key(record: dict[str, Any]) -> tuple[int, int]:
    return (
        MODEL_ORDER.get(record["model"], 99),
        EFFORT_ORDER.get(record["effort"], 99),
    )


def _leader(results: list[dict[str, Any]], category: str) -> dict[str, Any] | None:
    successful = [record for record in results if record.get("status") == "success"]
    if not successful:
        return None
    return sorted(
        successful,
        key=lambda record: (-record["scores"][category], record["wall_seconds"], _sort_key(record)),
    )[0]


def write_reports(results: list[dict[str, Any]], output_dir: Path, pack: str, cli_version: str) -> None:
    results = sorted(results, key=_sort_key)
    leaders = {
        category: _leader(results, category)
        for category in (*CATEGORY_MAX.keys(), "total")
    }
    summary = {
        "generated": datetime.now(UTC).isoformat(timespec="seconds"),
        "pack": pack,
        "cli_version": cli_version,
        "matrix_size": len(results),
        "category_max": CATEGORY_MAX,
        "leaders": {
            category: None if leader is None else {
                "model": leader["model"],
                "effort": leader["effort"],
                "score": leader["scores"][category],
                "wall_seconds": leader["wall_seconds"],
            }
            for category, leader in leaders.items()
        },
        "results": results,
    }
    (output_dir / "summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True), encoding="utf-8")

    lines = [
        f"# GPT-5.6 model/effort benchmark - {pack}",
        "",
        f"- Generated: {summary['generated']}",
        f"- Codex CLI: `{cli_version}`",
        f"- Matrix entries: {len(results)}",
        "- Score: deterministic 100-point rubric; higher is better. Latency breaks equal-quality ties.",
        "",
        "| Model | Effort | Mech /10 | Code /20 | Diagnose /20 | Security /20 | Arch /10 | Routing /20 | Total /100 | Seconds | Input | Cached | Output | Reasoning | Status |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    for record in results:
        scores = record["scores"]
        usage = record["usage"]
        lines.append(
            "| {model} | {effort} | {mechanical:.1f} | {coding:.1f} | {diagnosis:.1f} | "
            "{security:.1f} | {architecture:.1f} | {routing:.1f} | {total:.1f} | {wall:.1f} | "
            "{input_tokens} | {cached} | {output_tokens} | {reasoning} | {status} |".format(
                model=record["model"],
                effort=record["effort"],
                mechanical=scores["mechanical"],
                coding=scores["coding"],
                diagnosis=scores["diagnosis"],
                security=scores["security"],
                architecture=scores["architecture"],
                routing=scores["routing"],
                total=scores["total"],
                wall=record["wall_seconds"],
                input_tokens=usage["input_tokens"],
                cached=usage["cached_input_tokens"],
                output_tokens=usage["output_tokens"],
                reasoning=usage["reasoning_output_tokens"],
                status=record["status"],
            )
        )
    lines.extend(["", "## Category leaders", ""])
    for category, leader in leaders.items():
        if leader is None:
            lines.append(f"- {category}: no successful run")
        else:
            lines.append(
                f"- {category}: `{leader['model']}` / `{leader['effort']}` - "
                f"{leader['scores'][category]:.1f} points in {leader['wall_seconds']:.1f}s"
            )
    (output_dir / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def parse_combo(value: str) -> tuple[str, str]:
    try:
        model, effort = value.rsplit("/", 1)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("expected MODEL/EFFORT") from exc
    combo = (model, effort)
    if combo not in MODEL_EFFORT_MATRIX:
        raise argparse.ArgumentTypeError(f"unsupported benchmark combination: {value}")
    return combo


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pack", choices=tuple(PACKS), default="primary")
    parser.add_argument("--only", action="append", type=parse_combo, default=[])
    parser.add_argument("--concurrency", type=int, default=2)
    parser.add_argument("--timeout", type=int, default=600)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if args.concurrency < 1 or args.concurrency > 4:
        parser.error("--concurrency must be between 1 and 4")
    if args.timeout < 30:
        parser.error("--timeout must be at least 30 seconds")
    if not SCHEMA.is_file():
        parser.error(f"missing output schema: {SCHEMA}")

    matrix = tuple(args.only) if args.only else MODEL_EFFORT_MATRIX
    if args.dry_run:
        print(json.dumps({"pack": args.pack, "matrix": matrix}, indent=2))
        return 0

    codex = shutil.which("codex")
    if not codex:
        parser.error("codex executable not found")
    cli_version = subprocess.run(
        [codex, "--version"], capture_output=True, text=True, check=False, timeout=10
    ).stdout.strip()
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    output_dir = (args.output_dir or RESULTS_ROOT / f"{stamp}-{args.pack}").expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    pack = PACKS[args.pack]

    results: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        futures = {
            pool.submit(
                run_one,
                codex,
                pack,
                model,
                effort,
                output_dir,
                args.timeout,
                args.force,
            ): (model, effort)
            for model, effort in matrix
        }
        for future in as_completed(futures):
            model, effort = futures[future]
            try:
                results.append(future.result())
            except Exception as exc:  # noqa: BLE001 - preserve matrix evidence and continue
                print(f"ERROR {model} {effort}: {exc}", flush=True)
                results.append({
                    "model": model,
                    "effort": effort,
                    "status": "harness_error",
                    "scores": {**dict.fromkeys(CATEGORY_MAX, 0.0), "total": 0.0},
                    "wall_seconds": 0.0,
                    "usage": {
                        "input_tokens": 0,
                        "cached_input_tokens": 0,
                        "output_tokens": 0,
                        "reasoning_output_tokens": 0,
                    },
                    "error": str(exc),
                })

    write_reports(results, output_dir, args.pack, cli_version)
    failed = [record for record in results if record.get("status") != "success"]
    print(f"REPORT {output_dir / 'summary.md'}", flush=True)
    print(f"COMPLETE successful={len(results) - len(failed)} failed={len(failed)}", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
