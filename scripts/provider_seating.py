#!/usr/bin/env python3
"""Deterministic, registry-governed provider seat recommendations.

This module selects *recommendations*, never an authority grant.  A provider
first has to pass the registry's enabled, declared-role, and minimum trust-tier
checks; strength observations then order only the already-authorized seats.
That keeps an impressive free-tier benchmark from becoming a privilege
escalation.
"""

from __future__ import annotations

import argparse
import json
import os
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

try:
    from .provider_gateway import DECLARED_REASONING_SCORES, ProviderRegistry, ProviderRouter
except ImportError:  # direct script execution
    from provider_gateway import DECLARED_REASONING_SCORES, ProviderRegistry, ProviderRouter


VALID_SELECTION_FIELDS = frozenset({"reasoning", "benchmark", "cost", "context"})


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


@dataclass(frozen=True)
class SeatAssignment:
    seat: str
    role: str
    provider: str | None
    model: str | None
    reasoning_class: str | None
    benchmark_score: float | None
    cost_class: str | None
    context_window: int | None
    tool_use: bool | None
    observed: bool
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class _Candidate:
    provider: str
    model: str | None
    reasoning_class: str
    benchmark_score: float
    cost_class: str
    context_window: int | None
    tool_use: bool
    observed: bool


class ProviderSeatPlanner:
    """Evaluate exact seat rules from provider data without calling a provider."""

    def __init__(self, registry: ProviderRegistry, ledger_path: Path) -> None:
        self.registry = registry
        self.ledger_path = ledger_path.resolve()
        raw_policy = registry.data.get("seat_policy")
        if not isinstance(raw_policy, dict) or not raw_policy:
            raise ValueError("provider seat policy is required")
        self.policy = self._validate_policy(raw_policy)

    def _validate_policy(self, raw_policy: dict[str, Any]) -> dict[str, dict[str, Any]]:
        policy: dict[str, dict[str, Any]] = {}
        seen: set[str] = set()
        for seat, rule in raw_policy.items():
            if not isinstance(seat, str) or not seat or not isinstance(rule, dict):
                raise ValueError("invalid provider seat rule")
            role = rule.get("role")
            if not isinstance(role, str) or role not in self.registry.roles:
                raise ValueError(f"invalid provider seat role: {seat}")
            order = rule.get("selection_order")
            if (
                not isinstance(order, list)
                or not order
                or len(set(order)) != len(order)
                or any(field not in VALID_SELECTION_FIELDS for field in order)
            ):
                raise ValueError(f"invalid provider seat ordering: {seat}")
            costs = rule.get("cost_preference")
            if (
                not isinstance(costs, list)
                or not costs
                or any(not isinstance(cost, str) or not cost for cost in costs)
            ):
                raise ValueError(f"invalid provider cost preference: {seat}")
            distinct_from = rule.get("distinct_from")
            if distinct_from is not None and (
                not isinstance(distinct_from, str) or distinct_from not in seen
            ):
                raise ValueError(f"invalid provider seat independence rule: {seat}")
            gateway = rule.get("require_gateway_eligible", False)
            if not isinstance(gateway, bool):
                raise ValueError(f"invalid provider gateway seat rule: {seat}")
            policy[seat] = {
                "role": role,
                "selection_order": tuple(order),
                "cost_preference": tuple(costs),
                "distinct_from": distinct_from,
                "require_gateway_eligible": gateway,
            }
            seen.add(seat)
        return policy

    def _ledger_is_current(self, ledger: dict[str, Any]) -> bool:
        routing = self.registry.routing
        try:
            max_age = int(routing.get("strength_profile_max_age_days", 30))
        except (TypeError, ValueError):
            max_age = 30
        max_age = max(1, min(max_age, 365))
        if ledger.get("schema_version") != 2:
            return False
        try:
            observed = datetime.fromisoformat(str(ledger.get("observed_at")))
            if observed.tzinfo is None:
                return False
        except (TypeError, ValueError):
            return False
        return datetime.now(timezone.utc) - observed <= timedelta(days=max_age)

    def _candidate(self, provider: str, ledger: dict[str, Any]) -> _Candidate:
        config = self.registry.provider(provider)
        capability = config.get("capability_profile", {})
        capability = capability if isinstance(capability, dict) else {}
        reasoning_class = str(capability.get("reasoning_class", "unverified"))
        cost_class = str(capability.get("cost_class", "unverified"))
        tool_use = capability.get("tool_use") is True
        best: tuple[float, int, str, dict[str, Any]] | None = None
        if self._ledger_is_current(ledger):
            try:
                models = ledger["providers"][provider]["models"]
            except (KeyError, TypeError):
                models = {}
            if isinstance(models, dict):
                for model, entry in models.items():
                    profile = entry.get("strength_profile") if isinstance(entry, dict) else None
                    if not isinstance(model, str) or not isinstance(profile, dict):
                        continue
                    score = profile.get("benchmark_score")
                    context = profile.get("context_window")
                    if not isinstance(score, (int, float)) or isinstance(score, bool):
                        continue
                    context_value = context if isinstance(context, int) and not isinstance(context, bool) else 0
                    observed_class = profile.get("reasoning_class")
                    if isinstance(observed_class, str) and observed_class in DECLARED_REASONING_SCORES:
                        observed_rank = DECLARED_REASONING_SCORES[observed_class]
                    else:
                        observed_rank = DECLARED_REASONING_SCORES.get(reasoning_class, 0.0)
                    candidate = (float(score), context_value, model, profile)
                    if best is None or (observed_rank, *candidate[:3]) > (
                        DECLARED_REASONING_SCORES.get(str(best[3].get("reasoning_class")), 0.0),
                        best[0],
                        best[1],
                        best[2],
                    ):
                        best = candidate
        if best is None:
            return _Candidate(
                provider=provider,
                model=None,
                reasoning_class=reasoning_class,
                benchmark_score=DECLARED_REASONING_SCORES.get(reasoning_class, 0.0),
                cost_class=cost_class,
                context_window=None,
                tool_use=tool_use,
                observed=False,
            )
        score, context_value, model, profile = best
        observed_class = profile.get("reasoning_class")
        return _Candidate(
            provider=provider,
            model=model,
            reasoning_class=(
                observed_class
                if isinstance(observed_class, str)
                and observed_class in DECLARED_REASONING_SCORES
                else reasoning_class
            ),
            benchmark_score=score,
            cost_class=(profile.get("cost_class") if isinstance(profile.get("cost_class"), str) else cost_class),
            context_window=context_value or None,
            tool_use=profile.get("tool_use") is True,
            observed=True,
        )

    @staticmethod
    def _cost_rank(cost_class: str, preference: tuple[str, ...]) -> int:
        try:
            return len(preference) - preference.index(cost_class)
        except ValueError:
            return 0

    def _rank_key(
        self,
        candidate: _Candidate,
        rule: dict[str, Any],
        preferred_provider: str | None,
    ) -> tuple[Any, ...]:
        values: list[float | int] = []
        for field in rule["selection_order"]:
            if field == "reasoning":
                values.append(DECLARED_REASONING_SCORES.get(candidate.reasoning_class, 0.0))
            elif field == "benchmark":
                values.append(candidate.benchmark_score)
            elif field == "cost":
                values.append(self._cost_rank(candidate.cost_class, rule["cost_preference"]))
            else:  # context
                values.append(candidate.context_window or 0)
        # Configured controller breaks an otherwise exact tie; it never defeats
        # a stronger candidate because it is deliberately the last score.
        values.append(1 if candidate.provider == preferred_provider else 0)
        return (*[-value for value in values], candidate.provider)

    def select(
        self,
        seat: str,
        *,
        excluded_providers: set[str] | None = None,
        preferred_provider: str | None = None,
    ) -> SeatAssignment:
        rule = self.policy.get(seat)
        if rule is None:
            raise ValueError(f"unknown provider seat: {seat}")
        excluded = excluded_providers or set()
        ledger = _read_json(self.ledger_path)
        candidates: list[_Candidate] = []
        attestation_required = False
        for provider in self.registry.provider_names():
            if provider in excluded or not self.registry.allows_role(provider, rule["role"]):
                continue
            if rule["require_gateway_eligible"] and provider not in self.registry.gateway_names(
                role=rule["role"]
            ):
                continue
            if rule["require_gateway_eligible"] and not ProviderRouter._attestation_current(
                self.registry.provider(provider)
            ):
                attestation_required = True
                continue
            candidates.append(self._candidate(provider, ledger))
        if not candidates:
            reason = (
                "no_attested_authorized_provider"
                if attestation_required
                else "no_distinct_authorized_provider"
                if excluded
                else "no_authorized_provider"
            )
            return SeatAssignment(seat, rule["role"], None, None, None, None, None, None, None, False, reason)
        selected = min(
            candidates,
            key=lambda candidate: self._rank_key(candidate, rule, preferred_provider),
        )
        return SeatAssignment(
            seat=seat,
            role=rule["role"],
            provider=selected.provider,
            model=selected.model,
            reasoning_class=selected.reasoning_class,
            benchmark_score=selected.benchmark_score,
            cost_class=selected.cost_class,
            context_window=selected.context_window,
            tool_use=selected.tool_use,
            observed=selected.observed,
            reason="strength_policy",
        )

    def plan(self) -> dict[str, Any]:
        assignments: dict[str, SeatAssignment] = {}
        for seat, rule in self.policy.items():
            distinct_from = rule["distinct_from"]
            excluded: set[str] = set()
            if isinstance(distinct_from, str):
                prior = assignments[distinct_from]
                if prior.provider is not None:
                    excluded.add(prior.provider)
            preferred = self.registry.controller if seat == "driver" else None
            assignments[seat] = self.select(
                seat,
                excluded_providers=excluded,
                preferred_provider=preferred,
            )
        return {
            "schema_version": 1,
            "ledger_path": str(self.ledger_path),
            "seats": {seat: assignment.to_dict() for seat, assignment in assignments.items()},
        }


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description="Show the OJW registry-governed provider seat plan")
    parser.add_argument("--registry", type=Path, default=root / "config" / "providers.json")
    parser.add_argument(
        "--runtime",
        type=Path,
        default=Path(os.environ.get("OJW_RUNTIME_DIR", root / ".ojw-runtime")),
    )
    args = parser.parse_args()
    registry = ProviderRegistry(args.registry)
    planner = ProviderSeatPlanner(registry, args.runtime / "provider-capability-ledger.json")
    print(json.dumps(planner.plan(), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
