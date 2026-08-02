from __future__ import annotations

import json
from dataclasses import replace
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from scripts.provider_gateway import (
    PROBE_MAX_OUTPUT_TOKENS,
    HttpResponse,
    ProviderGateway,
    ProviderRegistry,
    ProviderRequest,
    ProviderRouter,
)
from scripts.provider_onboarding import onboarding_guidance
from scripts.provider_state import ProviderBudgetStore, ProviderStateStore

ROOT = Path(__file__).resolve().parents[1]


class FakeCredentials:
    def __init__(self, providers: tuple[str, ...] = ("groq",)) -> None:
        self.providers = providers

    def get(self, service: str) -> str | None:
        return "unit-test-key-not-a-real-secret" if any(
            provider.upper() in service for provider in self.providers
        ) else None


class FakeTransport:
    def __init__(self, responses: list[HttpResponse]) -> None:
        self.responses = responses
        self.calls: list[tuple[str, str, dict | None]] = []

    def request(self, method, url, api_key, *, payload=None, timeout=45):
        assert api_key == "unit-test-key-not-a-real-secret"
        self.calls.append((method, url, payload))
        return self.responses.pop(0)


def completion(
    *,
    finding: str = "bounded finding",
    status: int = 200,
    headers: dict[str, str] | None = None,
) -> HttpResponse:
    body = {
        "choices": [
            {
                "message": {
                    "content": json.dumps(
                        {
                            "findings": [finding],
                            "risks": ["bounded risk"],
                            "recommendation": "keep Codex in control",
                            "citations": [],
                            "proposed_diff": None,
                        }
                    )
                }
            }
        ],
        "usage": {"prompt_tokens": 20, "completion_tokens": 10},
    }
    return HttpResponse(status, headers or {}, json.dumps(body).encode())


def gateway(
    tmp_path,
    transport,
    providers=("groq",),
    *,
    environment: dict[str, str] | None = None,
    dotenv_path: Path | None = None,
    known_providers_path: Path | None = None,
    local_attestation: bool = True,
) -> ProviderGateway:
    config = json.loads((ROOT / "config" / "providers.json").read_text(encoding="utf-8"))
    config["external_routing"]["enabled"] = True
    config_path = tmp_path / "providers-enabled-for-unit-test.json"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    attestation_path = tmp_path / "provider-attestations.local.json"
    if local_attestation:
        attestation_path.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "providers": {
                        provider: {
                            "basis": "user_attested_no_payment_method",
                            "verified_at": date.today().isoformat(),
                            "valid_days": 14,
                        }
                        for provider in providers
                        if provider in config["providers"]
                        and config["providers"][provider].get("gateway_eligible") is True
                    },
                }
            ),
            encoding="utf-8",
        )
    return ProviderGateway.from_paths(
        config_path,
        tmp_path / "runtime",
        credential_store=FakeCredentials(providers),
        transport=transport,
        state_store=ProviderStateStore(tmp_path / "provider-state.json"),
        budget_store=ProviderBudgetStore(tmp_path / "provider-budget.json"),
        environment={} if environment is None else environment,
        dotenv_path=dotenv_path,
        known_providers_path=known_providers_path,
        attestation_path=attestation_path,
    )


def request(provider="groq") -> ProviderRequest:
    return ProviderRequest(
        task_kind="research",
        role="researcher",
        task="Assess a synthetic bounded task.",
        preferred_provider=provider,
    )


def test_registry_is_enabled_hard_free_only_and_has_exact_provider_set() -> None:
    registry = ProviderRegistry(ROOT / "config" / "providers.json")

    assert registry.routing["hard_free_only"] is True
    assert registry.routing["enabled"] is True
    assert registry.external_names() == ("groq", "cerebras", "sambanova", "openrouter")
    for provider in registry.external_names():
        config = registry.provider(provider)
        assert config["billing_fallback"] == "never"
        assert config["free_tier_attestation"]["basis"] == "per_user_attestation_required"
        assert ProviderRouter._attestation_current(config) is False
        assert "controller" not in config["allowed_roles"]
        assert "verifier" not in config["allowed_roles"]
        assert "judge" not in config["allowed_roles"]


def test_local_attestation_can_refresh_only_a_reviewed_gateway(tmp_path) -> None:
    data = json.loads((ROOT / "config" / "providers.json").read_text())
    config_path = tmp_path / "providers.json"
    config_path.write_text(json.dumps(data), encoding="utf-8")
    attestation_path = tmp_path / "provider-attestations.local.json"
    attestation_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "providers": {
                    "groq": {
                        "basis": "user_attested_no_payment_method",
                        "verified_at": date.today().isoformat(),
                        "valid_days": 14,
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    registry = ProviderRegistry(config_path, attestation_path=attestation_path)

    assert ProviderRouter._attestation_current(registry.provider("groq")) is True
    assert ProviderRouter._attestation_current(registry.provider("cerebras")) is False

    data = json.loads(attestation_path.read_text(encoding="utf-8"))
    data["providers"]["codex"] = {
        "basis": "user_attested_no_payment_method",
        "verified_at": date.today().isoformat(),
        "valid_days": 14,
    }
    attestation_path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="reviewed advisory gateway"):
        ProviderRegistry(config_path, attestation_path=attestation_path)


def test_registry_rejects_a_checked_in_user_attestation(tmp_path) -> None:
    data = json.loads((ROOT / "config" / "providers.json").read_text())
    data["providers"]["groq"]["free_tier_attestation"] = {
        "basis": "user_attested_no_payment_method",
        "verified_at": date.today().isoformat(),
        "valid_days": 14,
    }
    path = tmp_path / "providers.json"
    path.write_text(json.dumps(data), encoding="utf-8")

    with pytest.raises(ValueError, match="locally confirmed"):
        ProviderRegistry(path)


def test_registry_is_data_driven_but_rejects_untrusted_endpoints_and_role_promotion(tmp_path) -> None:
    data = json.loads((ROOT / "config" / "providers.json").read_text())
    synthetic = dict(data["providers"]["groq"])
    synthetic["allowed_hosts"] = ["api.synthetic.example"]
    synthetic["credential"] = {"keychain_service": "ojw-swarm/SYNTHETIC_API_KEY"}
    synthetic["endpoint"] = "https://api.synthetic.example/v1/chat/completions"
    data["providers"]["synthetic"] = synthetic
    path = tmp_path / "providers.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    registry = ProviderRegistry(path)
    assert "synthetic" in registry.gateway_names()
    assert registry.allows_role("synthetic", "researcher")
    assert not registry.allows_role("synthetic", "judge")

    data["providers"]["synthetic"]["endpoint"] = "https://attacker.example/chat"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="untrusted endpoint"):
        ProviderRegistry(path)

    data["providers"]["synthetic"]["endpoint"] = "https://api.synthetic.example/v1/chat/completions"
    data["providers"]["synthetic"]["allowed_roles"].append("judge")
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="violates trust tier"):
        ProviderRegistry(path)


def test_registry_rejects_retired_model_priority_values(tmp_path) -> None:
    data = json.loads((ROOT / "config" / "providers.json").read_text())
    data["providers"]["groq"]["models"][0]["priority"] = 100
    path = tmp_path / "providers.json"
    path.write_text(json.dumps(data), encoding="utf-8")

    with pytest.raises(ValueError, match="priority is retired"):
        ProviderRegistry(path)


def test_router_uses_fresh_benchmark_strength_over_declared_class(tmp_path) -> None:
    instance = gateway(tmp_path, FakeTransport([]))
    model = "openai/gpt-oss-120b"
    observed_at = datetime.now(timezone.utc).isoformat()
    instance.router.ledger_path.parent.mkdir(parents=True, exist_ok=True)
    instance.router.ledger_path.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "observed_at": observed_at,
                "providers": {
                    "groq": {
                        "models": {
                            model: {
                                "scores": {"research": 17.5},
                                "strength_profile": {
                                    "schema_version": 1,
                                    "observed_at": observed_at,
                                },
                            }
                        }
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    assert instance.router._capability_score("groq", model, "research") == 17.5


def test_gateway_role_policy_rejects_a_judge_request_before_transport(tmp_path) -> None:
    transport = FakeTransport([completion()])
    result = gateway(tmp_path, transport).call(replace(request(), role="judge"))

    assert result.status == "skipped"
    assert result.termination_reason == "role_not_allowed"
    assert transport.calls == []


def test_gateway_registry_requires_a_free_tier_attestation(tmp_path) -> None:
    data = json.loads((ROOT / "config" / "providers.json").read_text())
    data["providers"]["groq"].pop("free_tier_attestation")
    path = tmp_path / "providers.json"
    path.write_text(json.dumps(data), encoding="utf-8")

    with pytest.raises(ValueError, match="free-tier attestation"):
        ProviderRegistry(path)


def test_gateway_registry_requires_a_safe_signup_url(tmp_path) -> None:
    data = json.loads((ROOT / "config" / "providers.json").read_text())
    data["providers"]["groq"].pop("onboarding")
    path = tmp_path / "providers.json"
    path.write_text(json.dumps(data), encoding="utf-8")

    with pytest.raises(ValueError, match="provider onboarding"):
        ProviderRegistry(path)

    data["providers"]["groq"]["onboarding"] = {"signup_url": "http://example.test"}
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="invalid provider onboarding URL"):
        ProviderRegistry(path)


def test_onboarding_guidance_is_non_invoking_and_reports_declared_limits(tmp_path) -> None:
    transport = FakeTransport([])
    guidance = onboarding_guidance(gateway(tmp_path, transport, providers=()))

    assert guidance["status"] == "signup_required"
    assert guidance["ready_provider_ids"] == []
    assert transport.calls == []
    providers = {provider["id"]: provider for provider in guidance["providers"]}
    assert set(providers) == {"groq", "cerebras", "sambanova", "openrouter"}
    assert providers["groq"]["roles"] == ["researcher", "reviewer", "draft_worker"]
    assert providers["groq"]["declared_daily_allowance"][0] == {
        "model": "openai/gpt-oss-120b",
        "tokens_per_day": 200000,
        "requests_per_day": 1000,
    }
    assert providers["cerebras"]["declared_daily_allowance"][0]["tokens_per_day"] == 1000000
    assert providers["openrouter"]["declared_daily_allowance"] == [
        {"model": "openrouter/free", "requests_per_day": 50}
    ]


def test_onboarding_guidance_stays_quiet_when_a_free_provider_is_configured(tmp_path) -> None:
    guidance = onboarding_guidance(gateway(tmp_path, FakeTransport([])))

    assert guidance["status"] == "configured"
    assert guidance["ready_provider_ids"] == ["groq"]
    assert "providers" not in guidance


def test_onboarding_guidance_requires_local_attestation_for_a_detected_credential(tmp_path) -> None:
    guidance = onboarding_guidance(
        gateway(tmp_path, FakeTransport([]), local_attestation=False)
    )

    assert guidance["status"] == "attestation_required"
    assert guidance["credential_detected_provider_ids"] == ["groq"]


def _known_provider(provider: str, environment_name: str) -> dict:
    return {
        "schema_version": 1,
        "providers": {
            provider: {
                "environment_names": [environment_name],
                "provider": {
                    "adapter": "openai_chat_completions",
                    "allowed_roles": ["researcher"],
                    "auth": "api_key",
                    "billing_fallback": "never",
                    "capability_profile": {
                        "reasoning_class": "unverified",
                        "cost_class": "unverified",
                        "tool_use": False,
                    },
                    "credential": {"env_var": environment_name},
                    "enabled": False,
                    "gateway_eligible": False,
                    "trust_tier": "advisory",
                },
            }
        },
    }


def test_json_known_provider_and_dotenv_key_create_only_disabled_evidence(tmp_path) -> None:
    config_path = tmp_path / "providers.json"
    config_path.write_text((ROOT / "config" / "providers.json").read_text(), encoding="utf-8")
    known_path = tmp_path / "known-providers.json"
    known_path.write_text(json.dumps(_known_provider("synthetic", "SYNTHETIC_API_KEY")))
    dotenv_path = tmp_path / ".env"
    dotenv_path.write_text("SYNTHETIC_API_KEY=dotenv-unit-test-key\n", encoding="utf-8")

    registry = ProviderRegistry(
        config_path,
        known_providers_path=known_path,
        environment={},
        dotenv_path=dotenv_path,
    )
    transport = FakeTransport([])
    instance = ProviderGateway.from_paths(
        config_path,
        tmp_path / "runtime",
        credential_store=FakeCredentials(),
        transport=transport,
        environment={},
        dotenv_path=dotenv_path,
        known_providers_path=known_path,
    )

    assert "synthetic" in registry.provider_names(include_disabled=True)
    assert "synthetic" not in registry.provider_names()
    assert "synthetic" not in registry.gateway_names()
    assert not registry.allows_role("synthetic", "controller", include_disabled=True)
    assert registry.discovery_source("synthetic") == "dotenv"
    status = instance.status()["providers"]["synthetic"]
    assert status["credential_present"] is True
    assert status["credential_source"] == "dotenv"
    assert status["discovered"] is True
    assert "dotenv-unit-test-key" not in json.dumps(status)
    assert transport.calls == []


def test_environment_outranks_dotenv_for_discovered_credential(tmp_path) -> None:
    config_path = tmp_path / "providers.json"
    config_path.write_text((ROOT / "config" / "providers.json").read_text(), encoding="utf-8")
    known_path = tmp_path / "known-providers.json"
    known_path.write_text(json.dumps(_known_provider("synthetic", "SYNTHETIC_API_KEY")))
    dotenv_path = tmp_path / ".env"
    dotenv_path.write_text("SYNTHETIC_API_KEY=dotenv-unit-test-key\n", encoding="utf-8")
    instance = ProviderGateway.from_paths(
        config_path,
        tmp_path / "runtime",
        credential_store=FakeCredentials(),
        transport=FakeTransport([]),
        environment={"SYNTHETIC_API_KEY": "environment-unit-test-key"},
        dotenv_path=dotenv_path,
        known_providers_path=known_path,
    )

    status = instance.status()["providers"]["synthetic"]

    assert status["credential_source"] == "environment"
    assert "environment-unit-test-key" not in json.dumps(status)


def test_gitignored_local_known_provider_is_discovery_only(tmp_path) -> None:
    config_path = tmp_path / "providers.json"
    config_path.write_text((ROOT / "config" / "providers.json").read_text(), encoding="utf-8")
    known_path = tmp_path / "known-providers.json"
    local_path = tmp_path / "known-providers.local.json"
    local_path.write_text(json.dumps(_known_provider("localtest", "LOCALTEST_API_KEY")))

    registry = ProviderRegistry(
        config_path,
        known_providers_path=known_path,
        environment={"LOCALTEST_API_KEY": "local-test-key"},
    )

    assert "localtest" in registry.provider_names(include_disabled=True)
    assert "localtest" not in registry.provider_names()
    assert "localtest" not in registry.gateway_names()
    assert not registry.allows_role("localtest", "controller", include_disabled=True)
    assert registry.discovery_source("localtest") == "environment"


def test_known_provider_template_cannot_be_enabled_by_discovery(tmp_path) -> None:
    config_path = tmp_path / "providers.json"
    config_path.write_text((ROOT / "config" / "providers.json").read_text(), encoding="utf-8")
    known = _known_provider("synthetic", "SYNTHETIC_API_KEY")
    known["providers"]["synthetic"]["provider"]["enabled"] = True
    known_path = tmp_path / "known-providers.json"
    known_path.write_text(json.dumps(known), encoding="utf-8")

    with pytest.raises(ValueError, match="must remain disabled"):
        ProviderRegistry(
            config_path,
            known_providers_path=known_path,
            environment={"SYNTHETIC_API_KEY": "environment-unit-test-key"},
        )


def test_known_provider_template_cannot_claim_a_control_role(tmp_path) -> None:
    config_path = tmp_path / "providers.json"
    config_path.write_text((ROOT / "config" / "providers.json").read_text(), encoding="utf-8")
    known = _known_provider("synthetic", "SYNTHETIC_API_KEY")
    known["providers"]["synthetic"]["provider"]["allowed_roles"] = ["controller"]
    known["providers"]["synthetic"]["provider"]["trust_tier"] = "control"
    known_path = tmp_path / "known-providers.json"
    known_path.write_text(json.dumps(known), encoding="utf-8")

    with pytest.raises(ValueError, match="must remain advisory-only"):
        ProviderRegistry(
            config_path,
            known_providers_path=known_path,
            environment={"SYNTHETIC_API_KEY": "environment-unit-test-key"},
        )


def test_gateway_normalizes_output_and_never_persists_raw_key(tmp_path) -> None:
    transport = FakeTransport([completion(finding="use a provider-scoped circuit breaker")])
    result = gateway(tmp_path, transport).call(request())

    assert result.status == "completed"
    assert result.provider == "groq"
    assert result.findings == ("use a provider-scoped circuit breaker",)
    assert result.invocations()[0]["provider"] == "groq"
    persisted = "\n".join(
        path.read_text(errors="ignore")
        for path in tmp_path.rglob("*")
        if path.is_file()
    )
    assert "unit-test-key-not-a-real-secret" not in persisted
    assert "Authorization" not in persisted


def test_gateway_redacts_secret_like_packet_before_transport(tmp_path) -> None:
    transport = FakeTransport([completion()])
    secret = "".join(("sk-proj-", "abcdefghijklmnop123456"))
    result = gateway(tmp_path, transport).call(replace(request(), task=f"Review {secret}"))

    assert result.status == "completed"
    sent = json.dumps(transport.calls[0][2])
    assert secret not in sent
    assert "[REDACTED]" in sent


def test_probe_leaves_bounded_room_for_json_after_model_reasoning(tmp_path) -> None:
    transport = FakeTransport([completion()])

    result = gateway(tmp_path, transport).probe("groq")

    assert result.status == "completed"
    assert transport.calls[0][2]["max_tokens"] == PROBE_MAX_OUTPUT_TOKENS


def test_probe_budget_survives_hidden_reasoning(tmp_path) -> None:
    # Regression: at 384 tokens, openrouter/free spent the whole budget on hidden
    # reasoning and returned empty JSON, so a healthy provider probed as
    # `unavailable`. The probe budget must clear that overhead with room to spare.
    assert PROBE_MAX_OUTPUT_TOKENS >= 1_000


def test_gateway_requests_json_and_low_gpt_oss_reasoning(tmp_path) -> None:
    transport = FakeTransport([completion()])

    result = gateway(tmp_path, transport).call(request())

    assert result.status == "completed"
    payload = transport.calls[0][2]
    assert payload["response_format"] == {"type": "json_object"}
    assert payload["reasoning_effort"] == "low"


def test_gateway_uses_the_provider_declared_output_token_field(tmp_path) -> None:
    transport = FakeTransport([completion()])
    result = gateway(tmp_path, transport, providers=("cerebras",)).call(request("cerebras"))

    assert result.status == "completed"
    payload = transport.calls[0][2]
    assert payload["max_completion_tokens"] == 1200
    assert "max_tokens" not in payload


def test_gateway_disables_qwen_reasoning_for_bounded_advice(tmp_path) -> None:
    transport = FakeTransport([completion()])

    result = gateway(tmp_path, transport).call(
        replace(request(), preferred_model="qwen/qwen3.6-27b")
    )

    assert result.status == "completed"
    assert transport.calls[0][2]["reasoning_effort"] == "none"


def test_paid_response_fails_closed_and_disables_only_that_provider(tmp_path) -> None:
    transport = FakeTransport([HttpResponse(402, {}, b'{"error":"credits required"}')])
    instance = gateway(tmp_path, transport)
    result = instance.call(request())

    assert result.status == "unavailable"
    assert result.termination_reason == "paid_blocked"
    assert instance.state_store.get("groq").reason_code == "paid_blocked"
    assert instance.state_store.get("cerebras").available


def test_rate_limit_suspends_one_provider_until_reset(tmp_path) -> None:
    transport = FakeTransport([HttpResponse(429, {"retry-after": "60"}, b"{}")])
    instance = gateway(tmp_path, transport)
    result = instance.call(request())

    assert result.termination_reason == "quota"
    assert not instance.state_store.get("groq").available
    assert instance.state_store.get("sambanova").available
    assert result.attempts[0].quota_reset_at


def test_openrouter_discovery_accepts_only_zero_price_free_models(tmp_path) -> None:
    models = HttpResponse(
        200,
        {},
        json.dumps(
            {
                "data": [
                    {
                        "id": "vendor/free-model:free",
                        "pricing": {"prompt": "0", "completion": "0", "request": "0"},
                    },
                    {
                        "id": "vendor/paid-model",
                        "pricing": {"prompt": "0.01", "completion": "0", "request": "0"},
                    },
                    {
                        "id": "vendor/misleading:free",
                        "pricing": {"prompt": "0", "completion": "0.01", "request": "0"},
                    },
                ]
            }
        ).encode(),
    )
    transport = FakeTransport([models, completion()])
    result = gateway(tmp_path, transport, providers=("openrouter",)).call(request("openrouter"))

    assert result.status == "completed"
    assert result.model == "vendor/free-model:free"
    assert transport.calls[1][2]["model"] == "vendor/free-model:free"


def test_malformed_output_is_rejected_without_raw_response_persistence(tmp_path) -> None:
    malformed = HttpResponse(
        200,
        {},
        json.dumps({"choices": [{"message": {"content": "not json SECRET_BODY"}}]}).encode(),
    )
    result = gateway(tmp_path, FakeTransport([malformed])).call(request())

    assert result.status == "unavailable"
    assert result.termination_reason == "malformed_output"
    persisted = "\n".join(
        path.read_text(errors="ignore")
        for path in tmp_path.rglob("*")
        if path.is_file()
    )
    assert "SECRET_BODY" not in persisted
