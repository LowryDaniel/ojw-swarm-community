from __future__ import annotations

import json
import sys
from pathlib import Path

from scripts.provider_capability_benchmark import CASES, main, run
from scripts.provider_gateway import ProviderAttempt, ProviderRegistry, ProviderResult


class FakeGateway:
    def __init__(self, registry_path) -> None:
        self.registry = ProviderRegistry(registry_path)
        self.calls = []

    def call(self, request):
        self.calls.append(request)
        model = request.preferred_model or "vendor/dynamic:free"
        proposed = "--- a/file.py\n+++ b/file.py\n" if request.role == "draft_worker" else None
        return ProviderResult(
            status="completed",
            termination_reason="success",
            provider=request.preferred_provider,
            model=model,
            role=request.role,
            findings=(request.task, "second independent option"),
            risks=(request.task,),
            recommendation=request.task,
            proposed_diff=proposed,
            attempts=(
                ProviderAttempt(
                    provider=request.preferred_provider,
                    model=model,
                    role=request.role,
                    status="completed",
                    termination_reason="success",
                    invoked=True,
                    latency_seconds=1.0,
                ),
            ),
        )


def test_benchmark_has_fifteen_bounded_cases_across_five_categories() -> None:
    assert len(CASES) == 15
    assert {case.category for case in CASES} == {
        "simple",
        "research",
        "code",
        "adversarial",
        "novel",
    }


def test_benchmark_dry_run_resolves_its_checkout_runtime_default(
    monkeypatch, capsys
) -> None:
    monkeypatch.setattr(sys, "argv", ["provider_capability_benchmark.py", "--dry-run", "--limit", "1"])

    assert main() == 0
    assert json.loads(capsys.readouterr().out)[0]["case_id"] == "simple-1"


def test_benchmark_writes_scores_not_model_output(tmp_path) -> None:
    registry_path = Path(__file__).resolve().parents[1] / "config" / "providers.json"
    gateway = FakeGateway(registry_path)

    ledger = run(gateway, limit=15)

    assert ledger["case_count"] == 15
    assert ledger["completed_count"] == 15
    assert len(gateway.calls) == 15
    assert set(ledger["providers"]) == {"groq", "cerebras", "sambanova", "openrouter"}
    assert ledger["schema_version"] == 2
    profile = ledger["providers"]["groq"]["models"]["openai/gpt-oss-120b"][
        "strength_profile"
    ]
    assert profile == {
        "schema_version": 1,
        "observed_at": ledger["observed_at"],
        "reasoning_class": "general",
        "latency_band": "fast",
        "cost_class": "free",
        "context_window": None,
        "tool_use": False,
        "benchmark_score": 80.0,
    }
    assert "findings" not in str(ledger)
    assert "proposed_diff" not in str(ledger)


def test_benchmark_returns_an_empty_ledger_when_no_gateway_is_eligible(tmp_path) -> None:
    root = Path(__file__).resolve().parents[1]
    data = json.loads((root / "config" / "providers.json").read_text())
    for provider in ("groq", "cerebras", "sambanova", "openrouter"):
        data["providers"][provider]["enabled"] = False
    registry_path = tmp_path / "providers.json"
    registry_path.write_text(json.dumps(data), encoding="utf-8")
    gateway = FakeGateway(registry_path)

    ledger = run(gateway, limit=15)

    assert ledger["case_count"] == 0
    assert ledger["completed_count"] == 0
    assert ledger["providers"] == {}
    assert gateway.calls == []
