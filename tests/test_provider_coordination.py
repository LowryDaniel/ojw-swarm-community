from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import scripts.coordination as coordination
from scripts.coordination import CoordinationEvent, CoordinationLog
from scripts.provider_state import ProviderBudgetStore, ProviderStateStore


def test_provider_quota_is_isolated_and_resumes_after_reset(tmp_path) -> None:
    now = datetime(2026, 7, 12, 20, 0, tzinfo=timezone.utc)
    store = ProviderStateStore(tmp_path / "provider-state.json")

    suspended = store.suspend(
        "test-provider",
        reset_at=now + timedelta(hours=1),
        reset_source="provider_relative_reset",
        now=now,
    )

    assert suspended.last_observed_at == "2026-07-12T20:00:00+00:00"
    assert suspended.last_probe_at == "2026-07-12T21:00:00+00:00"
    assert suspended.probe_status == "scheduled"
    assert suspended.reset_source == "provider_relative_reset"
    assert not store.get("test-provider", now=now + timedelta(minutes=30)).available
    assert store.get("codex", now=now + timedelta(minutes=30)).available
    resumed = store.get("test-provider", now=now + timedelta(hours=2))
    assert resumed.available
    assert resumed.probe_status == "due"
    assert resumed.last_probe_at == "2026-07-12T22:00:00+00:00"


def test_provider_state_rejects_past_reset_and_path_like_name(tmp_path) -> None:
    store = ProviderStateStore(tmp_path / "provider-state.json")
    now = datetime.now(timezone.utc)

    with pytest.raises(ValueError):
        store.suspend("../test-provider", reset_at=now + timedelta(hours=1), now=now)
    with pytest.raises(ValueError):
        store.suspend("test-provider", reset_at=now - timedelta(seconds=1), now=now)


def test_coordination_is_provider_tagged_and_contains_no_free_form_prompt(tmp_path) -> None:
    log = CoordinationLog(tmp_path / "task", "ojw-test")
    log.initialize(prompt_hash="abc123")
    log.append(
        CoordinationEvent(
            provider="codex",
            role="router",
            model="gpt-5.6-luna",
            effort="low",
            status="passed",
            evidence="route.json",
        )
    )
    log.append(
        CoordinationEvent(
            provider="codex",
            role="verifier",
            model="gpt-5.6-luna",
            effort="low",
            status="passed",
            evidence="verifier.json",
        )
    )

    markdown = log.markdown_path.read_text(encoding="utf-8")
    events = [json.loads(line) for line in log.jsonl_path.read_text(encoding="utf-8").splitlines()]
    assert "gpt-5.6-luna" in markdown
    assert [event["provider"] for event in events] == ["codex", "codex"]
    assert "prompt" not in events[0]


def test_coordination_append_requires_initialization(tmp_path) -> None:
    log = CoordinationLog(tmp_path / "task", "ojw-test")

    with pytest.raises(RuntimeError, match="not initialized"):
        log.append(CoordinationEvent(provider="codex", role="router", status="passed"))

    assert not log.markdown_path.exists()
    assert not log.jsonl_path.exists()


def test_coordination_append_rejects_a_symlinked_markdown_log(tmp_path) -> None:
    task = tmp_path / "task"
    task.mkdir()
    outside = tmp_path / "outside.md"
    outside.write_text("outside\n", encoding="utf-8")
    log = CoordinationLog(task, "ojw-test")
    log.markdown_path.symlink_to(outside)

    with pytest.raises(RuntimeError, match="unsafe coordination log"):
        log.append(CoordinationEvent(provider="codex", role="router", status="passed"))

    assert outside.read_text(encoding="utf-8") == "outside\n"
    assert not log.jsonl_path.exists()


def test_coordination_append_fails_closed_without_nofollow(tmp_path, monkeypatch) -> None:
    log = CoordinationLog(tmp_path / "task", "ojw-test")
    log.initialize(prompt_hash="abc123")
    before = log.markdown_path.read_text(encoding="utf-8")
    monkeypatch.delattr(coordination.os, "O_NOFOLLOW", raising=False)

    with pytest.raises(RuntimeError, match="symlink-safe coordination append unsupported"):
        log.append(CoordinationEvent(provider="codex", role="router", status="passed"))

    assert log.markdown_path.read_text(encoding="utf-8") == before
    assert not log.jsonl_path.exists()


def test_coordination_rejects_secret_like_or_multiline_evidence(tmp_path) -> None:
    log = CoordinationLog(tmp_path / "task", "ojw-test")
    log.initialize(prompt_hash="abc123")

    with pytest.raises(ValueError):
        log.append(
            CoordinationEvent(
                provider="codex",
                role="worker",
                status="failed",
                evidence="secret=abc\nsecond-line",
            )
        )


def test_coordination_accepts_provider_model_labels_but_rejects_markdown_control(
    tmp_path,
) -> None:
    log = CoordinationLog(tmp_path / "task", "ojw-test")
    log.initialize(prompt_hash="abc123")
    log.append(
        CoordinationEvent(
            provider="codex",
            role="reviewer",
            status="blocked",
            model="gpt-5.6-luna",
            termination="external_blocker",
        )
    )

    event = json.loads(log.jsonl_path.read_text(encoding="utf-8").splitlines()[0])
    assert event["model"] == "gpt-5.6-luna"
    for model in ("bad|model", "bad`model", "bad\nmodel"):
        with pytest.raises(ValueError):
            log.append(
                CoordinationEvent(
                    provider="codex",
                    role="reviewer",
                    status="failed",
                    model=model,
                    termination="external_blocker",
                )
            )


def test_unsupported_provider_cannot_enter_coordination_log(tmp_path) -> None:
    log = CoordinationLog(tmp_path / "task", "ojw-test")
    log.initialize(prompt_hash="abc123")

    for role in ("controller", "judge", "verifier", "router"):
        with pytest.raises(ValueError):
            log.append(CoordinationEvent(provider="groq", role=role, status="passed"))


def test_coordination_reads_the_registry_trust_policy(tmp_path) -> None:
    root = Path(__file__).resolve().parents[1]
    data = json.loads((root / "config" / "providers.json").read_text())
    synthetic = dict(data["providers"]["groq"])
    synthetic["allowed_hosts"] = ["api.synthetic.example"]
    synthetic["credential"] = {"keychain_service": "ojw-swarm/SYNTHETIC_API_KEY"}
    synthetic["endpoint"] = "https://api.synthetic.example/v1/chat/completions"
    data["providers"]["synthetic"] = synthetic
    registry_path = tmp_path / "providers.json"
    registry_path.write_text(json.dumps(data), encoding="utf-8")

    log = CoordinationLog(tmp_path / "task", "ojw-test", registry_path=registry_path)
    log.initialize(prompt_hash="abc123", controller="claude")
    log.append(CoordinationEvent(provider="synthetic", role="researcher", status="passed"))

    with pytest.raises(ValueError, match="unsupported role"):
        log.append(CoordinationEvent(provider="synthetic", role="judge", status="passed"))


def test_copilot_is_restricted_to_the_worker_role(tmp_path) -> None:
    log = CoordinationLog(tmp_path / "task", "ojw-test")
    log.initialize(prompt_hash="abc123")
    log.append(
        CoordinationEvent(
            provider="copilot",
            role="worker",
            model="gpt-5.6-sol",
            effort="high",
            status="passed",
        )
    )
    for role in ("controller", "router", "verifier", "judge", "researcher"):
        with pytest.raises(ValueError):
            log.append(CoordinationEvent(provider="copilot", role=role, status="passed"))


@pytest.mark.parametrize("provider", ["groq", "cerebras", "sambanova", "openrouter"])
@pytest.mark.parametrize("role", ["researcher", "reviewer", "draft_worker"])
def test_registered_external_providers_are_advisory_only(tmp_path, provider, role) -> None:
    log = CoordinationLog(tmp_path / "task", "ojw-test")
    log.initialize(prompt_hash="abc123")

    log.append(
        CoordinationEvent(
            provider=provider,
            role=role,
            model="test-model",
            effort="provider-default",
            status="passed",
            evidence="external-advisory.json",
            termination="success",
        )
    )

    event = json.loads(log.jsonl_path.read_text(encoding="utf-8").splitlines()[0])
    assert event["provider"] == provider
    assert event["role"] == role


def test_budget_store_preserves_ten_percent_request_reserve(tmp_path) -> None:
    store = ProviderBudgetStore(tmp_path / "provider-budget.json")
    now = datetime(2026, 7, 13, 12, 0, tzinfo=timezone.utc)
    limits = {"rpm": 5, "rpd": 20, "tpm": 1000, "tpd": 10000}

    for _ in range(4):
        assert store.can_consume(
            "cerebras",
            "gpt-oss-120b",
            limits=limits,
            estimated_tokens=100,
            now=now,
        ).allowed
        store.record_attempt(
            "cerebras",
            "gpt-oss-120b",
            tokens=100,
            limits=limits,
            now=now,
        )

    denied = store.can_consume(
        "cerebras",
        "gpt-oss-120b",
        limits=limits,
        estimated_tokens=100,
        now=now,
    )
    assert denied.allowed is False
    assert denied.reason == "rpm_reserve"


def test_budget_store_uses_observed_limits_without_cross_provider_leak(tmp_path) -> None:
    store = ProviderBudgetStore(tmp_path / "provider-budget.json")
    now = datetime(2026, 7, 13, 12, 0, tzinfo=timezone.utc)
    store.record_attempt(
        "groq",
        "openai/gpt-oss-120b",
        tokens=50,
        limits={"rpd": 1000},
        observed_limits={"rpd": 2},
        now=now,
    )

    assert not store.can_consume(
        "groq",
        "openai/gpt-oss-120b",
        limits={"rpd": 1000},
        estimated_tokens=10,
        now=now,
    ).allowed
    assert store.can_consume(
        "sambanova",
        "gpt-oss-120b",
        limits={"rpd": 20},
        estimated_tokens=10,
        now=now,
    ).allowed
