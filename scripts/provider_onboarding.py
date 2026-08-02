#!/usr/bin/env python3
"""Show non-invoking provider onboarding guidance from the reviewed registry.

The registry is the authority for provider eligibility and declared limits.  A
credential being absent is a configuration fact, not a reason to make a paid
call or to broaden a provider's role.  This utility therefore reads status and
prints only safe metadata: signup links, approved advisory roles, credential
variable names, and the rate limits currently declared in the registry.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any

try:
    from .provider_gateway import ProviderGateway
except ImportError:  # direct script execution
    from provider_gateway import ProviderGateway


def _positive_int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def _declared_daily_allowance(config: dict[str, Any]) -> list[dict[str, Any]]:
    """Return model-level daily limits without inventing token allowances."""
    allowances: list[dict[str, Any]] = []
    models = config.get("models")
    if not isinstance(models, list):
        return allowances
    for model in models:
        if not isinstance(model, dict) or not isinstance(model.get("id"), str):
            continue
        limits = model.get("limits")
        limits = limits if isinstance(limits, dict) else {}
        allowance: dict[str, Any] = {"model": model["id"]}
        tokens_per_day = _positive_int(limits.get("tpd"))
        requests_per_day = _positive_int(limits.get("rpd"))
        if tokens_per_day is not None:
            allowance["tokens_per_day"] = tokens_per_day
        if requests_per_day is not None:
            allowance["requests_per_day"] = requests_per_day
        if tokens_per_day is None and requests_per_day is None:
            allowance["daily_allowance"] = "not_declared"
        allowances.append(allowance)
    return allowances


def onboarding_guidance(gateway: ProviderGateway) -> dict[str, Any]:
    """Report configured free providers, or safe signup steps when none exist.

    ``gateway.status`` only resolves a credential in memory and never invokes a
    provider.  Its result deliberately contains presence/source information,
    not a credential value.
    """
    status = gateway.status()
    statuses = status.get("providers")
    statuses = statuses if isinstance(statuses, dict) else {}
    gateway_names = gateway.registry.gateway_names()
    ready = [
        provider
        for provider in gateway_names
        if isinstance(statuses.get(provider), dict)
        and statuses[provider].get("credential_present") is True
        and statuses[provider].get("free_tier_attestation_current") is True
    ]
    if ready:
        return {
            "schema_version": 1,
            "status": "configured",
            "ready_provider_ids": ready,
            "message": "At least one reviewed free advisory provider is configured; no signup is needed.",
        }

    providers: list[dict[str, Any]] = []
    for provider in gateway_names:
        config = gateway.registry.provider(provider)
        onboarding = config.get("onboarding")
        onboarding = onboarding if isinstance(onboarding, dict) else {}
        providers.append(
            {
                "id": provider,
                "signup_url": onboarding.get("signup_url"),
                "roles": config.get("allowed_roles", []),
                "credential_environment_names": list(
                    gateway.registry.credential_environment_names(provider)
                ),
                "declared_daily_allowance": _declared_daily_allowance(config),
            }
        )
    attestation_required = [
        provider
        for provider in gateway_names
        if isinstance(statuses.get(provider), dict)
        and statuses[provider].get("credential_present") is True
        and statuses[provider].get("free_tier_attestation_current") is not True
    ]
    if attestation_required:
        return {
            "schema_version": 1,
            "status": "attestation_required",
            "ready_provider_ids": [],
            "credential_detected_provider_ids": attestation_required,
            "message": (
                "A reviewed advisory-provider credential was found, but its account has not been "
                "locally confirmed as having no payment method. Verify the account terms, then run "
                "`python3 -m scripts.community attest PROVIDER --confirm-no-payment-method`. "
                "The confirmation expires and never grants a control-plane role."
            ),
            "providers": providers,
        }
    return {
        "schema_version": 1,
        "status": "signup_required",
        "ready_provider_ids": [],
        "message": (
            "No reviewed free advisory-provider credential is configured. "
            "The limits below are registry-declared, not a promise by the provider; "
            "verify the account limit at signup before promotion."
        ),
        "providers": providers,
    }


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(
        description="Show non-invoking OJW free-provider signup guidance"
    )
    parser.add_argument("--registry", type=Path, default=root / "config" / "providers.json")
    parser.add_argument(
        "--runtime",
        type=Path,
        default=Path(os.environ.get("OJW_RUNTIME_DIR", root / ".ojw-runtime")),
    )
    args = parser.parse_args()
    gateway = ProviderGateway.from_paths(args.registry, args.runtime)
    print(json.dumps(onboarding_guidance(gateway), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
