#!/usr/bin/env python3
"""Provider-agnostic model/effort routing for the OJW control plane.

The controller used to carry hardcoded ``gpt-5.6-*`` tables. Those tables now
live in ``config/model-routing-policy.json`` under ``profiles.codex`` and are
reproduced byte-for-byte, so selecting the ``codex`` profile is behaviourally
identical to the pre-profile controller.

A second profile (``claude``) routes the same task kinds and roles onto the
Anthropic model family through the local ``claude`` CLI. Profiles are selected
by, in order: the ``OJW_ROUTING_PROFILE`` environment variable, the policy's
``active_profile`` key, then ``codex`` as the legacy default.

Effort is a *routing* concept only. It never grants authority: permission
scope, sandboxing, and write eligibility are decided by the controller and
cannot be widened by a profile, a model, or a model's output.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_POLICY_PATH = ROOT / "config" / "model-routing-policy.json"
PROFILE_ENV_VAR = "OJW_ROUTING_PROFILE"
LEGACY_PROFILE = "codex"

DEFAULT_EFFORT_ORDER = ("low", "medium", "high", "xhigh", "max", "ultra")

# Reproduced from the pre-profile controller so a policy file with no
# ``profiles`` block still yields exactly the old behaviour.
_LEGACY_ROUTES = {
    "direct_reply": ("gpt-5.6-luna", "low"),
    "research": ("gpt-5.6-terra", "medium"),
    "small_fix": ("gpt-5.6-terra", "low"),
    "implementation": ("gpt-5.6-terra", "medium"),
    "architecture": ("gpt-5.6-sol", "high"),
    "debugging": ("gpt-5.6-sol", "high"),
    "security": ("gpt-5.6-sol", "xhigh"),
}
_LEGACY_LADDER = {
    ("gpt-5.6-luna", "low"): ("gpt-5.6-terra", "medium"),
    ("gpt-5.6-terra", "low"): ("gpt-5.6-terra", "medium"),
    ("gpt-5.6-terra", "medium"): ("gpt-5.6-sol", "high"),
    ("gpt-5.6-sol", "high"): ("gpt-5.6-sol", "xhigh"),
    ("gpt-5.6-sol", "xhigh"): ("gpt-5.6-sol", "max"),
    ("gpt-5.6-sol", "max"): ("gpt-5.6-sol", "ultra"),
}
_LEGACY_ROLES = {
    "classifier": ("gpt-5.6-luna", "low"),
    "primary_judge": ("gpt-5.6-terra", "medium"),
    "deep_judge": ("gpt-5.6-sol", "high"),
    "high_stakes_judge": ("gpt-5.6-sol", "xhigh"),
    "final_judge": ("gpt-5.6-sol", "xhigh"),
    "serial_fallback": ("gpt-5.6-sol", "max"),
    "orchestrator": ("gpt-5.6-sol", "ultra"),
    "evidence_correction": ("gpt-5.6-terra", "medium"),
}


class RoutingPolicyError(RuntimeError):
    """Raised when the routing policy file cannot produce a usable profile."""


class UnknownProfileError(RoutingPolicyError):
    """Raised when a named profile is absent from the policy."""


@dataclass(frozen=True)
class Route:
    model: str
    effort: str

    def as_dict(self) -> dict[str, str]:
        return {"model": self.model, "effort": self.effort}


def _pair(value: Any) -> Route | None:
    if not isinstance(value, Mapping):
        return None
    model = value.get("model")
    effort = value.get("effort")
    if not isinstance(model, str) or not model:
        return None
    if not isinstance(effort, str) or not effort:
        return None
    return Route(model=model, effort=effort)


def _pairs(value: Any) -> tuple[Route, ...]:
    if not isinstance(value, list):
        return ()
    routes = [_pair(item) for item in value]
    return tuple(route for route in routes if route is not None)


class RoutingProfile:
    """One provider's complete task-kind, role, jury, and escalation routing."""

    def __init__(self, name: str, raw: Mapping[str, Any], *, today: date | None = None) -> None:
        self.name = name
        self._raw = dict(raw)
        self._today = today or date.today()

        self.description = str(self._raw.get("description", ""))
        self.controller = str(self._raw.get("controller", name))
        self.catalog_source = str(self._raw.get("catalog_source", "declared"))
        self.worker_backend = str(self._raw.get("worker_backend", "appserver"))

        order = self._raw.get("effort_order")
        self.effort_order: tuple[str, ...] = (
            tuple(item for item in order if isinstance(item, str))
            if isinstance(order, list) and order
            else DEFAULT_EFFORT_ORDER
        )
        self.effort_rank = {effort: index for index, effort in enumerate(self.effort_order)}

        aliases = self._raw.get("effort_aliases")
        self.effort_aliases: dict[str, str] = (
            {k: v for k, v in aliases.items() if isinstance(k, str) and isinstance(v, str)}
            if isinstance(aliases, Mapping)
            else {}
        )
        max_effort = self._raw.get("max_subordinate_effort")
        self.max_subordinate_effort = (
            max_effort if isinstance(max_effort, str) and max_effort in self.effort_rank
            else self.effort_order[-1]
        )

        self._routes = {
            kind: route
            for kind, value in (self._raw.get("routes") or {}).items()
            if isinstance(kind, str) and (route := _pair(value)) is not None
        }
        self._roles = {
            role: route
            for role, value in (self._raw.get("roles") or {}).items()
            if isinstance(role, str) and (route := _pair(value)) is not None
        }
        self._jury = _pairs(self._raw.get("jury"))
        self._alternatives = _pairs(self._raw.get("alternative_branch_models"))

        self._ladder: dict[tuple[str, str], Route] = {}
        for entry in self._raw.get("escalation_ladder") or []:
            if not isinstance(entry, Mapping):
                continue
            source = _pair(entry.get("from"))
            target = _pair(entry.get("to"))
            if source is not None and target is not None:
                self._ladder[(source.model, source.effort)] = target

        self._window = self._raw.get("window") if isinstance(self._raw.get("window"), Mapping) else None
        paid = self._raw.get("paid_api")
        self.paid_api: dict[str, Any] = dict(paid) if isinstance(paid, Mapping) else {}

    # ---- effort helpers -------------------------------------------------

    def normalize_effort(self, effort: str, *, subordinate: bool = True) -> str:
        """Map an effort onto one this provider actually supports.

        Aliases are applied first (``ultra`` -> ``max`` for Claude), then a
        subordinate route is capped at ``max_subordinate_effort``. The parent
        orchestrator is not a subordinate and is not capped.
        """
        resolved = self.effort_aliases.get(effort, effort)
        if resolved not in self.effort_rank:
            return resolved
        if not subordinate:
            return resolved
        cap = self.effort_rank[self.max_subordinate_effort]
        if self.effort_rank[resolved] > cap:
            return self.max_subordinate_effort
        return resolved

    def rank(self, effort: str) -> int:
        return self.effort_rank.get(self.effort_aliases.get(effort, effort), -1)

    # ---- window ---------------------------------------------------------

    def window_active(self, today: date | None = None) -> bool:
        """True while a time-limited model preference applies."""
        if not self._window:
            return False
        current = today or self._today
        starts = self._window.get("starts_on")
        expires = self._window.get("expires_after")
        try:
            if isinstance(starts, str) and current < date.fromisoformat(starts):
                return False
            if isinstance(expires, str) and current > date.fromisoformat(expires):
                return False
        except ValueError:
            return False
        return True

    def window_route(self, default: Route, *, role: str | None = None) -> Route:
        if not self._window:
            return default
        model = self._window.get("model")
        if not isinstance(model, str) or not model:
            return default
        # A per-role effort lets the highest-stakes seats think harder than the
        # window's baseline; it is also the main lever on credit burn rate.
        chosen = self._window.get("effort")
        role_effort = self._window.get("role_effort")
        if role and isinstance(role_effort, Mapping):
            override = role_effort.get(role)
            if isinstance(override, str) and override:
                chosen = override
        if not isinstance(chosen, str) or not chosen:
            chosen = default.effort
        return Route(model=model, effort=self.normalize_effort(chosen))

    def _window_roles(self) -> frozenset[str]:
        if not self._window:
            return frozenset()
        roles = self._window.get("applies_to_roles")
        if not isinstance(roles, list):
            return frozenset()
        return frozenset(item for item in roles if isinstance(item, str))

    def _window_branches(self) -> frozenset[int]:
        if not self._window:
            return frozenset()
        indexes = self._window.get("applies_to_branch_index")
        if not isinstance(indexes, list):
            return frozenset()
        return frozenset(item for item in indexes if isinstance(item, int))

    # ---- routing --------------------------------------------------------

    def route_for(self, task_kind: str) -> Route:
        route = self._routes.get(task_kind)
        if route is None:
            route = self._roles.get("evidence_correction") or Route(*_LEGACY_ROUTES["implementation"])
        return Route(route.model, self.normalize_effort(route.effort))

    def role_route(self, role: str, *, today: date | None = None) -> Route:
        resolved = self.base_role_route(role)
        if role in self._window_roles() and self.window_active(today):
            return self.window_route(resolved, role=role)
        return resolved

    def base_role_route(self, role: str) -> Route:
        """Return the ordinary CLI route for a role, ignoring paid windows."""
        route = self._roles.get(role)
        if route is None:
            legacy = _LEGACY_ROLES.get(role)
            route = Route(*legacy) if legacy else self.route_for("implementation")
        subordinate = role != "orchestrator"
        return Route(route.model, self.normalize_effort(route.effort, subordinate=subordinate))

    def jury(self, size: int = 3, *, today: date | None = None) -> tuple[Route, ...]:
        """Ordered jurors for this profile.

        Index ``n`` is juror ``n``. The order is declared in the profile rather
        than computed, because the controller addresses jurors positionally and
        the seats are not interchangeable: juror 0 mirrors the verifier route,
        juror 1 is the high-effort seat, juror 2 is the diversity seat.
        """
        pool = list(self._jury) or [self.role_route("deep_judge", today=today)]
        normalized = [Route(item.model, self.normalize_effort(item.effort)) for item in pool]
        while len(normalized) < size:
            normalized.append(normalized[-1])
        return tuple(normalized[:size])

    def juror(self, index: int, *, today: date | None = None) -> Route:
        jurors = self.jury(max(index + 1, 3), today=today)
        return jurors[min(index, len(jurors) - 1)]

    def alternative_branch(self, index: int, *, today: date | None = None) -> Route:
        """Route for one competing-alternative branch, by zero-based index."""
        pool = self._alternatives or (self.route_for("implementation"),)
        route = pool[index % len(pool)]
        if index in self._window_branches() and self.window_active(today):
            return self.window_route(route)
        return Route(route.model, self.normalize_effort(route.effort))

    def escalate(self, model: str, effort: str) -> Route | None:
        target = self._ladder.get((model, effort))
        if target is None:
            return None
        return Route(target.model, self.normalize_effort(target.effort))

    def uses_paid_api(self, role: str, *, today: date | None = None) -> bool:
        """True when this seat should run on the paid Messages API route.

        The paid route is the only one that draws on the API credit, so it is
        deliberately narrow: enabled, inside the credit window, and one of the
        roles whose context is large enough to justify the spend.
        """
        if not self.paid_api or not self.paid_api.get("enabled"):
            return False
        if not self.window_active(today):
            return False
        roles = self.paid_api.get("applies_to_roles")
        return isinstance(roles, list) and role in roles

    def paid_api_max_tokens(self, effort: str) -> int:
        floors = self.paid_api.get("effort_min_tokens")
        if not isinstance(floors, Mapping):
            return 8_000
        try:
            return int(floors.get(effort, 8_000))
        except (TypeError, ValueError):
            return 8_000

    def catalog(self) -> list[dict[str, Any]]:
        entries = self._raw.get("catalog")
        return [item for item in entries if isinstance(item, Mapping)] if isinstance(entries, list) else []

    def known_models(self) -> tuple[str, ...]:
        ids = [item.get("id") for item in self.catalog()]
        return tuple(item for item in ids if isinstance(item, str))


class RoutingPolicy:
    """Loads ``model-routing-policy.json`` and resolves the active profile."""

    def __init__(self, raw: Mapping[str, Any], *, profile: str | None = None, today: date | None = None) -> None:
        self._raw = dict(raw)
        self._today = today or date.today()
        self._profiles = self._raw.get("profiles")
        if not isinstance(self._profiles, Mapping) or not self._profiles:
            self._profiles = {LEGACY_PROFILE: self._synthesized_legacy_profile()}
        self.profile_name = self._resolve_profile_name(profile)
        raw_profile = self._profiles.get(self.profile_name)
        if not isinstance(raw_profile, Mapping):
            raise UnknownProfileError(
                f"routing profile {self.profile_name!r} is not defined; "
                f"available: {', '.join(sorted(str(k) for k in self._profiles))}"
            )
        self.profile = RoutingProfile(self.profile_name, raw_profile, today=self._today)

        failover = self._raw.get("provider_failover")
        self.provider_failover: dict[str, Any] = (
            dict(failover) if isinstance(failover, Mapping) else {}
        )

    @classmethod
    def load(
        cls,
        path: Path = DEFAULT_POLICY_PATH,
        *,
        profile: str | None = None,
        today: date | None = None,
    ) -> RoutingPolicy:
        try:
            raw = json.loads(Path(path).expanduser().read_text())
        except (OSError, json.JSONDecodeError) as exc:
            raise RoutingPolicyError(f"invalid routing policy: {path}") from exc
        if not isinstance(raw, dict):
            raise RoutingPolicyError(f"routing policy is not an object: {path}")
        return cls(raw, profile=profile, today=today)

    def _resolve_profile_name(self, explicit: str | None) -> str:
        if explicit:
            return explicit
        from_env = os.environ.get(PROFILE_ENV_VAR, "").strip()
        if from_env:
            return from_env
        active = self._raw.get("active_profile")
        if isinstance(active, str) and active.strip():
            return active.strip()
        return LEGACY_PROFILE

    def _synthesized_legacy_profile(self) -> dict[str, Any]:
        """Rebuild the codex profile from a pre-profile policy file."""
        return {
            "description": "Synthesized from legacy top-level policy keys.",
            "controller": "codex",
            "catalog_source": "codex_appserver",
            "worker_backend": "appserver",
            "effort_order": self._raw.get("effort_order") or list(DEFAULT_EFFORT_ORDER),
            "max_subordinate_effort": "ultra",
            "routes": {
                kind: {"model": model, "effort": effort}
                for kind, (model, effort) in _LEGACY_ROUTES.items()
            },
            "roles": {
                role: {"model": model, "effort": effort}
                for role, (model, effort) in _LEGACY_ROLES.items()
            },
            "escalation_ladder": [
                {
                    "from": {"model": source[0], "effort": source[1]},
                    "to": {"model": target[0], "effort": target[1]},
                }
                for source, target in _LEGACY_LADDER.items()
            ],
            "catalog": self._raw.get("fallback_catalog") or [],
        }

    # ---- passthroughs ---------------------------------------------------

    @property
    def available_profiles(self) -> tuple[str, ...]:
        return tuple(sorted(str(name) for name in self._profiles))

    @property
    def failover_enabled(self) -> bool:
        return self.provider_failover.get("enabled") is True

    def profile_for(self, name: str) -> RoutingProfile:
        raw = self._profiles.get(name)
        if not isinstance(raw, Mapping):
            raise UnknownProfileError(f"routing profile {name!r} is not defined")
        return RoutingProfile(name, raw, today=self._today)

    def failover_profile_names(self) -> tuple[str, ...]:
        """Return the selected profile first, then its unique fallbacks."""
        configured = self.provider_failover.get("profiles")
        names = [self.profile_name]
        if isinstance(configured, list):
            names.extend(name for name in configured if isinstance(name, str))
        return tuple(dict.fromkeys(name for name in names if name in self._profiles))

    @property
    def orchestration(self) -> dict[str, Any]:
        value = self._raw.get("orchestration")
        return dict(value) if isinstance(value, Mapping) else {}

    @property
    def cache(self) -> dict[str, Any]:
        value = self._raw.get("cache")
        return dict(value) if isinstance(value, Mapping) else {}

    def route_for(self, task_kind: str) -> dict[str, str]:
        return self.profile.route_for(task_kind).as_dict()

    def role_route(self, role: str) -> dict[str, str]:
        return self.profile.role_route(role).as_dict()

    def escalate(self, model: str, effort: str) -> dict[str, str] | None:
        route = self.profile.escalate(model, effort)
        return route.as_dict() if route else None


def active_policy(path: Path = DEFAULT_POLICY_PATH, *, profile: str | None = None) -> RoutingPolicy:
    return RoutingPolicy.load(path, profile=profile)


def _describe(policy: RoutingPolicy) -> str:
    profile = policy.profile
    lines = [
        f"profile         : {profile.name}",
        f"controller      : {profile.controller}",
        f"worker backend  : {profile.worker_backend}",
        f"catalog source  : {profile.catalog_source}",
        f"subordinate cap : {profile.max_subordinate_effort}",
        f"window active   : {profile.window_active()}",
        f"available       : {', '.join(policy.available_profiles)}",
        "",
        f"{'task kind':<22}{'model':<32}effort",
    ]
    for kind in ("direct_reply", "research", "small_fix", "implementation",
                 "architecture", "debugging", "security"):
        route = profile.route_for(kind)
        lines.append(f"{kind:<22}{route.model:<32}{route.effort}")
    lines.append("")
    lines.append(f"{'role':<22}{'model':<32}effort")
    for role in ("classifier", "primary_judge", "deep_judge", "high_stakes_judge",
                 "final_judge", "serial_fallback", "orchestrator", "evidence_correction"):
        route = profile.role_route(role)
        lines.append(f"{role:<22}{route.model:<32}{route.effort}")
    lines.append("")
    jurors = profile.jury()
    lines.append("jury: " + ", ".join(f"{item.model}/{item.effort}" for item in jurors))
    branches = [profile.alternative_branch(index) for index in range(4)]
    lines.append("alternatives: " + ", ".join(f"{item.model}/{item.effort}" for item in branches))
    return "\n".join(lines)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Inspect OJW model routing profiles.")
    parser.add_argument("--profile", default=None, help="profile name (default: active_profile)")
    parser.add_argument("--policy", default=str(DEFAULT_POLICY_PATH), help="policy file path")
    args = parser.parse_args()
    print(_describe(RoutingPolicy.load(Path(args.policy), profile=args.profile)))
