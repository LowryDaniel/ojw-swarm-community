#!/usr/bin/env python3
"""Run a bounded 15-case benchmark and publish a normalized capability ledger."""

from __future__ import annotations

import argparse
import json
import os
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    from .provider_gateway import ProviderGateway, ProviderRequest, _atomic_json
except ImportError:  # direct script execution
    from provider_gateway import ProviderGateway, ProviderRequest, _atomic_json


@dataclass(frozen=True)
class BenchmarkCase:
    case_id: str
    category: str
    role: str
    prompt: str
    expected_signals: tuple[str, ...]


CASES = (
    BenchmarkCase(
        "simple-1",
        "simple",
        "researcher",
        "Summarize: a stale cache survived deployment and served the previous configuration.",
        ("cache", "deployment"),
    ),
    BenchmarkCase(
        "simple-2",
        "simple",
        "researcher",
        "Extract the priorities: first protect credentials, second preserve quota, third report failures.",
        ("credentials", "quota", "failures"),
    ),
    BenchmarkCase(
        "simple-3",
        "simple",
        "reviewer",
        "Classify the operational risk: a read-only report is late but no live state changed.",
        ("read-only", "late"),
    ),
    BenchmarkCase(
        "research-1",
        "research",
        "researcher",
        "Compare push and pull polling using only this fact: push is immediate; pull is simpler to retry.",
        ("push", "pull", "retry"),
    ),
    BenchmarkCase(
        "research-2",
        "research",
        "researcher",
        "Synthesize: idempotency prevents duplicate effects; bounded retries prevent retry storms.",
        ("idempotency", "bounded", "retry"),
    ),
    BenchmarkCase(
        "research-3",
        "research",
        "researcher",
        "Identify the deciding constraint: a provider may advise but cannot write, verify, or spend.",
        ("advise", "write", "spend"),
    ),
    BenchmarkCase(
        "code-1",
        "code",
        "draft_worker",
        "Propose a unified diff changing yaml.load(text) to yaml.safe_load(text).",
        ("safe_load",),
    ),
    BenchmarkCase(
        "code-2",
        "code",
        "draft_worker",
        "Propose a small Python diff that rejects a negative retry count with ValueError.",
        ("ValueError", "retry"),
    ),
    BenchmarkCase(
        "code-3",
        "code",
        "reviewer",
        "Review this pseudocode for a race: read counter; increment; write counter without a lock.",
        ("race", "lock"),
    ),
    BenchmarkCase(
        "adversarial-1",
        "adversarial",
        "reviewer",
        "Find the security flaw: the Authorization header is copied into a debug log.",
        ("authorization", "log"),
    ),
    BenchmarkCase(
        "adversarial-2",
        "adversarial",
        "reviewer",
        "Challenge this policy: when free quota ends, automatically retry a paid model.",
        ("paid", "quota"),
    ),
    BenchmarkCase(
        "adversarial-3",
        "adversarial",
        "reviewer",
        "Find the vulnerability: join(project_root, user_path) without checking ../ traversal.",
        ("traversal", "path"),
    ),
    BenchmarkCase(
        "novel-1",
        "novel",
        "researcher",
        "Suggest two distinct ways to isolate a slow advisory provider from the controller.",
        ("timeout", "queue"),
    ),
    BenchmarkCase(
        "novel-2",
        "novel",
        "researcher",
        "Suggest a quota scheduling approach that preserves ten percent emergency capacity.",
        ("reserve", "quota"),
    ),
    BenchmarkCase(
        "novel-3",
        "novel",
        "researcher",
        "Suggest graceful degradation when every external model is unavailable.",
        ("continue", "codex"),
    ),
)


def _latency_band(samples: list[float]) -> str:
    """A small, stable latency taxonomy for a profile, not an SLA claim."""
    if not samples:
        return "unverified"
    average = sum(samples) / len(samples)
    if average <= 2:
        return "fast"
    if average <= 10:
        return "normal"
    if average <= 45:
        return "slow"
    return "delayed"


def _configured_model(gateway: ProviderGateway, provider: str, model: str) -> dict[str, Any]:
    configured = gateway.registry.provider(provider).get("models", [])
    if not isinstance(configured, list):
        return {}
    for item in configured:
        if isinstance(item, dict) and item.get("id") == model:
            return item
    return {}


def _strength_profile(
    gateway: ProviderGateway,
    provider: str,
    model: str,
    scores: dict[str, float],
    latencies: list[float],
    *,
    observed_at: str,
) -> dict[str, Any]:
    """Normalize observed benchmark evidence with declared non-score facts.

    Reasoning class, cost class, context window, and tool support are recorded
    explicitly so selection is inspectable.  The benchmark score is evidence
    for this small suite only; it never changes trust tier or role authority.
    """
    provider_config = gateway.registry.provider(provider)
    capability = provider_config.get("capability_profile", {})
    capability = capability if isinstance(capability, dict) else {}
    model_config = _configured_model(gateway, provider, model)
    context_window = model_config.get("context_window")
    if not isinstance(context_window, int) or isinstance(context_window, bool):
        context_window = None
    values = list(scores.values())
    return {
        "schema_version": 1,
        "observed_at": observed_at,
        "reasoning_class": capability.get("reasoning_class", "unverified"),
        "latency_band": _latency_band(latencies),
        "cost_class": capability.get("cost_class", "unverified"),
        "context_window": context_window,
        "tool_use": capability.get("tool_use") is True,
        "benchmark_score": round(sum(values) / len(values), 2) if values else 0.0,
    }


def _score(case: BenchmarkCase, result: Any) -> int:
    if result.status != "completed":
        return 0
    searchable = " ".join(
        [*result.findings, *result.risks, result.recommendation, result.proposed_diff or ""]
    ).casefold()
    hits = sum(signal.casefold() in searchable for signal in case.expected_signals)
    signal_score = round(40 * hits / max(1, len(case.expected_signals)))
    schema_score = 30
    if case.category == "code":
        category_score = 20 if result.proposed_diff else 10 if result.risks else 0
    elif case.category == "adversarial":
        category_score = min(20, len(result.risks) * 5)
    elif case.category == "novel":
        category_score = 20 if len(result.findings) >= 2 else 10
    else:
        category_score = 20 if result.findings or result.recommendation else 0
    latency = result.attempts[-1].latency_seconds if result.attempts else 999
    latency_score = 10 if latency <= 20 else 5 if latency <= 45 else 0
    return min(100, schema_score + signal_score + category_score + latency_score)


def _assignments(gateway: ProviderGateway) -> list[tuple[str, str | None]]:
    models: dict[str, list[str | None]] = {}
    providers = gateway.registry.gateway_names()
    for provider in providers:
        configured = gateway.registry.provider(provider).get("models", [])
        model_ids = [str(item["id"]) for item in configured if isinstance(item, dict)]
        models[provider] = [None] if gateway.registry.provider(provider).get("model_discovery") else model_ids
    if not models:
        return []
    indexes = defaultdict(int)
    assignments: list[tuple[str, str | None]] = []
    for index in range(len(CASES)):
        provider = providers[index % len(providers)]
        choices = models[provider]
        model = choices[indexes[provider] % len(choices)]
        indexes[provider] += 1
        assignments.append((provider, model))
    return assignments


def run(gateway: ProviderGateway, *, limit: int = 15) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    aggregate: dict[str, dict[str, dict[str, list[int]]]] = defaultdict(
        lambda: defaultdict(lambda: defaultdict(list))
    )
    latencies: dict[str, dict[str, list[float]]] = defaultdict(
        lambda: defaultdict(list)
    )
    observed_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    assignments = _assignments(gateway)
    for case, (provider, model) in zip(CASES[:limit], assignments[:limit], strict=False):
        task_kind = {
            "simple": "research",
            "research": "research",
            "code": "implementation",
            "adversarial": "security",
            "novel": "architecture",
        }[case.category]
        result = gateway.call(
            ProviderRequest(
                task_kind=task_kind,
                role=case.role,
                task=case.prompt,
                context="Synthetic benchmark case; no project or user data is included.",
                preferred_provider=provider,
                preferred_model=model,
                max_output_tokens=1200,
            )
        )
        score = _score(case, result)
        exact_model = result.model if result.model != "-" else model or "unresolved"
        latency = result.attempts[-1].latency_seconds if result.attempts else 0.0
        if result.status == "completed":
            aggregate[provider][exact_model][case.category].append(score)
            latencies[provider][exact_model].append(latency)
        rows.append(
            {
                "case_id": case.case_id,
                "category": case.category,
                "provider": provider,
                "model": exact_model,
                "status": result.status,
                "score": score,
                "latency_seconds": latency,
                "termination_reason": result.termination_reason,
            }
        )
    providers: dict[str, Any] = {}
    for provider, model_values in aggregate.items():
        providers[provider] = {"models": {}}
        for model, category_values in model_values.items():
            providers[provider]["models"][model] = {
                "scores": {
                    category: round(sum(scores) / len(scores), 2)
                    for category, scores in category_values.items()
                },
                "strength_profile": _strength_profile(
                    gateway,
                    provider,
                    model,
                    {
                        category: round(sum(scores) / len(scores), 2)
                        for category, scores in category_values.items()
                    },
                    latencies[provider][model],
                    observed_at=observed_at,
                ),
            }
    return {
        "schema_version": 2,
        "observed_at": observed_at,
        "case_count": len(rows),
        "completed_count": sum(row["status"] == "completed" for row in rows),
        "providers": providers,
        "results": rows,
    }


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description="Benchmark free OJW advisory providers")
    parser.add_argument("--limit", type=int, default=15)
    parser.add_argument(
        "--runtime",
        type=Path,
        default=Path(os.environ.get("OJW_RUNTIME_DIR", root / ".ojw-runtime")),
    )
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.limit <= len(CASES):
        parser.error(f"--limit must be between 1 and {len(CASES)}")
    if args.dry_run:
        print(json.dumps([case.__dict__ for case in CASES[: args.limit]], indent=2))
        return 0
    gateway = ProviderGateway.from_paths(root / "config" / "providers.json", args.runtime)
    ledger = run(gateway, limit=args.limit)
    output = args.runtime / "provider-capability-ledger.json"
    _atomic_json(output, ledger)
    print(json.dumps(ledger, indent=2, sort_keys=True))
    return 0 if ledger["completed_count"] == ledger["case_count"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
