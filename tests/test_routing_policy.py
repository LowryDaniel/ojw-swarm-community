from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

routing_policy = importlib.import_module("routing_policy")

ROOT = Path(__file__).resolve().parents[1]
POLICY = ROOT / "config" / "model-routing-policy.json"

# The exact tables the controller carried before profiles existed. These are the
# contract: selecting the codex profile must reproduce them byte for byte.
LEGACY_ROUTES = {
    "direct_reply": ("gpt-5.6-luna", "low"),
    "research": ("gpt-5.6-terra", "medium"),
    "small_fix": ("gpt-5.6-terra", "low"),
    "implementation": ("gpt-5.6-terra", "medium"),
    "architecture": ("gpt-5.6-sol", "high"),
    "debugging": ("gpt-5.6-sol", "high"),
    "security": ("gpt-5.6-sol", "xhigh"),
}
LEGACY_LADDER = {
    ("gpt-5.6-luna", "low"): ("gpt-5.6-terra", "medium"),
    ("gpt-5.6-terra", "low"): ("gpt-5.6-terra", "medium"),
    ("gpt-5.6-terra", "medium"): ("gpt-5.6-sol", "high"),
    ("gpt-5.6-sol", "high"): ("gpt-5.6-sol", "xhigh"),
    ("gpt-5.6-sol", "xhigh"): ("gpt-5.6-sol", "max"),
    ("gpt-5.6-sol", "max"): ("gpt-5.6-sol", "ultra"),
}


def _policy(profile: str | None = None):
    return routing_policy.RoutingPolicy.load(POLICY, profile=profile)


# ---- the Codex profile must not drift -----------------------------------


@pytest.mark.parametrize("task_kind,expected", sorted(LEGACY_ROUTES.items()))
def test_codex_profile_reproduces_legacy_routes(task_kind: str, expected: tuple[str, str]) -> None:
    route = _policy("codex").profile.route_for(task_kind)
    assert (route.model, route.effort) == expected


@pytest.mark.parametrize("source,expected", sorted(LEGACY_LADDER.items()))
def test_codex_profile_reproduces_legacy_escalation(
    source: tuple[str, str], expected: tuple[str, str]
) -> None:
    escalated = _policy("codex").profile.escalate(*source)
    assert escalated is not None
    assert (escalated.model, escalated.effort) == expected


def test_codex_profile_escalation_terminates_at_the_top() -> None:
    assert _policy("codex").profile.escalate("gpt-5.6-sol", "ultra") is None


def test_codex_profile_keeps_ultra_for_subordinates() -> None:
    profile = _policy("codex").profile
    assert profile.max_subordinate_effort == "ultra"
    assert profile.normalize_effort("ultra") == "ultra"


def test_codex_profile_has_no_time_limited_window() -> None:
    assert _policy("codex").profile.window_active() is False


# ---- profile selection ---------------------------------------------------


def test_active_profile_is_used_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(routing_policy.PROFILE_ENV_VAR, raising=False)
    assert _policy().profile_name == "codex"


def test_environment_variable_overrides_active_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(routing_policy.PROFILE_ENV_VAR, "codex")
    assert _policy().profile_name == "codex"


def test_explicit_argument_outranks_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(routing_policy.PROFILE_ENV_VAR, "codex")
    assert _policy("claude").profile_name == "claude"


def test_unknown_profile_is_rejected() -> None:
    with pytest.raises(routing_policy.UnknownProfileError):
        _policy("gemini")


def test_policy_without_profiles_synthesizes_the_legacy_codex_profile(tmp_path: Path) -> None:
    legacy = tmp_path / "legacy-policy.json"
    legacy.write_text(json.dumps({"fallback_catalog": [], "effort_order": ["low", "medium"]}))

    policy = routing_policy.RoutingPolicy.load(legacy)

    assert policy.profile_name == "codex"
    for task_kind, expected in LEGACY_ROUTES.items():
        route = policy.profile.route_for(task_kind)
        assert (route.model, route.effort) == expected


def test_both_profiles_are_available() -> None:
    assert _policy().available_profiles == ("claude", "codex")


def test_failover_order_starts_with_the_selected_profile() -> None:
    assert _policy("codex").failover_profile_names() == ("codex", "claude")
    assert _policy("claude").failover_profile_names() == ("claude", "codex")


# ---- the Claude profile --------------------------------------------------


@pytest.mark.parametrize(
    "task_kind,expected",
    [
        ("direct_reply", ("default", "low")),
        ("small_fix", ("sonnet", "low")),
        ("research", ("sonnet", "medium")),
        ("implementation", ("sonnet", "medium")),
        ("architecture", ("opus", "high")),
        ("debugging", ("opus", "high")),
        ("security", ("opus", "xhigh")),
    ],
)
def test_claude_profile_routes(task_kind: str, expected: tuple[str, str]) -> None:
    route = _policy("claude").profile.route_for(task_kind)
    assert (route.model, route.effort) == expected


def test_claude_caps_subordinate_effort_at_max() -> None:
    profile = _policy("claude").profile
    # The Claude CLI has no ultra tier, so a subordinate must never be handed one.
    assert profile.normalize_effort("ultra") == "max"
    assert profile.normalize_effort("max") == "max"


def test_claude_escalation_climbs_model_before_effort() -> None:
    profile = _policy("claude").profile
    assert profile.escalate("sonnet", "high") == routing_policy.Route("opus", "high")
    assert profile.escalate("opus", "max") is None


def test_every_claude_route_is_in_the_declared_catalog() -> None:
    profile = _policy("claude").profile
    known = set(profile.known_models())
    for task_kind in LEGACY_ROUTES:
        assert profile.route_for(task_kind).model in known
    for role in ("classifier", "primary_judge", "final_judge", "orchestrator"):
        assert profile.role_route(role).model in known


# ---- community-safe Claude defaults -------------------------------------


def test_claude_profile_has_no_personal_credit_window() -> None:
    profile = _policy("claude").profile
    assert profile.window_active() is False
    assert [profile.alternative_branch(index).model for index in range(4)] == [
        "sonnet",
        "opus",
        "sonnet",
        "default",
    ]


# ---- jury diversity ------------------------------------------------------


@pytest.mark.parametrize("profile_name", ["codex", "claude"])
def test_jury_members_are_distinct(profile_name: str) -> None:
    jurors = _policy(profile_name).profile.jury(3)
    assert len(jurors) == 3
    assert len({(item.model, item.effort) for item in jurors}) == 3


def test_claude_jury_keeps_three_distinct_model_effort_seats() -> None:
    jurors = _policy("claude").profile.jury(3)
    assert [(item.model, item.effort) for item in jurors] == [
        ("sonnet", "high"),
        ("opus", "max"),
        ("sonnet", "max"),
    ]


def test_final_judge_is_the_highest_available_effort() -> None:
    assert _policy("codex").profile.role_route("final_judge") == routing_policy.Route(
        "gpt-5.6-sol", "max"
    )
    assert _policy("claude").profile.role_route("final_judge") == routing_policy.Route(
        "opus", "max"
    )


def test_orchestrator_is_not_capped_like_a_subordinate() -> None:
    codex = _policy("codex").profile.role_route("orchestrator")
    assert (codex.model, codex.effort) == ("gpt-5.6-sol", "ultra")
