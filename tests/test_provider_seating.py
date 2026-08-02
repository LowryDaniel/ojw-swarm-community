from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path

from scripts.provider_gateway import ProviderRegistry
from scripts.provider_seating import ProviderSeatPlanner

ROOT = Path(__file__).resolve().parents[1]


def _planner(
    tmp_path,
    data: dict | None = None,
    *,
    attestations: dict[str, dict] | None = None,
) -> ProviderSeatPlanner:
    registry_path = tmp_path / "providers.json"
    registry_path.write_text(
        json.dumps(data or json.loads((ROOT / "config" / "providers.json").read_text())),
        encoding="utf-8",
    )
    attestation_path = tmp_path / "provider-attestations.local.json"
    if attestations is not None:
        attestation_path.write_text(
            json.dumps({"schema_version": 1, "providers": attestations}),
            encoding="utf-8",
        )
    return ProviderSeatPlanner(
        ProviderRegistry(registry_path, attestation_path=attestation_path),
        tmp_path / "strength-ledger.json",
    )


def test_seat_plan_keeps_judge_independent_of_the_worker(tmp_path) -> None:
    plan = _planner(tmp_path).plan()["seats"]

    assert plan["driver"]["provider"] == "codex"
    assert plan["worker"]["provider"] == "claude"
    assert plan["judge"]["provider"] == "codex"
    assert plan["judge"]["provider"] != plan["worker"]["provider"]
    assert plan["fanout"]["provider"] is None
    assert plan["fanout"]["reason"] == "no_attested_authorized_provider"


def test_seat_plan_fails_closed_when_no_distinct_judge_exists(tmp_path) -> None:
    data = json.loads((ROOT / "config" / "providers.json").read_text())
    data["providers"]["codex"]["enabled"] = False
    data["controller"] = "claude"
    planner = _planner(tmp_path, data)

    plan = planner.plan()["seats"]

    assert plan["worker"]["provider"] == "claude"
    assert plan["judge"]["provider"] is None
    assert plan["judge"]["reason"] == "no_distinct_authorized_provider"


def test_fresh_strength_ledger_changes_only_the_authorized_fanout_choice(tmp_path) -> None:
    planner = _planner(
        tmp_path,
        attestations={
            "groq": {
                "basis": "user_attested_no_payment_method",
                "verified_at": date.today().isoformat(),
                "valid_days": 14,
            }
        },
    )
    observed_at = datetime.now(timezone.utc).isoformat()
    planner.ledger_path.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "observed_at": observed_at,
                "providers": {
                    "groq": {
                        "models": {
                            "openai/gpt-oss-120b": {
                                "strength_profile": {
                                    "reasoning_class": "general",
                                    "benchmark_score": 99,
                                    "cost_class": "free",
                                    "context_window": None,
                                    "tool_use": False,
                                }
                            }
                        }
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    plan = planner.plan()["seats"]

    assert plan["fanout"]["provider"] == "groq"
    assert plan["fanout"]["observed"] is True
    # The high benchmark cannot promote the provider into a control role.
    assert plan["driver"]["provider"] == "codex"
