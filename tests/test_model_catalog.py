from __future__ import annotations

import importlib
import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

model_catalog = importlib.import_module("model_catalog")


ROOT = Path(__file__).resolve().parents[1]
POLICY = ROOT / "config" / "model-routing-policy.json"


def _write_cache(path: Path, *, fetched_at: float, models: list[dict]) -> None:
    path.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "fetched_at": fetched_at,
                "models": models,
            }
        )
    )


def _model(model_id: str = "model-efficient", effort: str = "low") -> dict:
    return {
        "id": model_id,
        "default_reasoning_effort": effort,
        "supported_reasoning_efforts": [effort],
        "hidden": False,
        "is_default": False,
    }


def test_parse_model_list_normalizes_app_server_response() -> None:
    payload = {
        "data": [
            {
                "id": "model-balanced",
                "model": "model-balanced",
                "defaultReasoningEffort": "medium",
                "supportedReasoningEfforts": [
                    {"reasoningEffort": "low", "description": "fast"},
                    {"reasoningEffort": "medium", "description": "balanced"},
                ],
                "hidden": False,
                "isDefault": True,
            }
        ],
        "nextCursor": None,
    }

    models = model_catalog.parse_model_list(payload, source="live")

    assert models == [
        model_catalog.ModelInfo(
            id="model-balanced",
            default_reasoning_effort="medium",
            supported_reasoning_efforts=("low", "medium"),
            hidden=False,
            is_default=True,
            source="live",
        )
    ]


def test_fresh_cache_avoids_live_catalogue_call(tmp_path: Path) -> None:
    cache = tmp_path / "catalog.json"
    _write_cache(cache, fetched_at=time.time(), models=[_model()])
    calls = 0

    def fail_if_called() -> list[model_catalog.ModelInfo]:
        nonlocal calls
        calls += 1
        raise AssertionError("live fetch should not run for a fresh cache")

    catalog = model_catalog.ModelCatalog(
        cache_path=cache,
        policy_path=POLICY,
        profile="codex",
        ttl_seconds=600,
        live_fetcher=fail_if_called,
    )

    models = catalog.list_models()

    assert calls == 0
    assert models[0].id == "model-efficient"
    assert models[0].source == "cache"


def test_live_failure_uses_policy_fallback_when_cache_is_too_old(tmp_path: Path) -> None:
    cache = tmp_path / "catalog.json"
    _write_cache(cache, fetched_at=1, models=[_model("obsolete-model")])

    def fail_live() -> list[model_catalog.ModelInfo]:
        raise model_catalog.CatalogUnavailable("app-server unavailable")

    catalog = model_catalog.ModelCatalog(
        cache_path=cache,
        policy_path=POLICY,
        profile="codex",
        ttl_seconds=60,
        max_stale_seconds=120,
        live_fetcher=fail_live,
    )

    models = catalog.list_models()

    assert models
    assert all(item.source == "policy" for item in models)
    assert "obsolete-model" not in {item.id for item in models}


def test_resolve_treats_ultra_as_a_normal_highest_effort(tmp_path: Path) -> None:
    cache = tmp_path / "catalog.json"
    _write_cache(
        cache,
        fetched_at=time.time(),
        models=[
            {
                "id": "model-parallel",
                "default_reasoning_effort": "medium",
                "supported_reasoning_efforts": ["medium", "ultra"],
                "hidden": False,
                "is_default": False,
            }
        ],
    )
    catalog = model_catalog.ModelCatalog(
        cache_path=cache, policy_path=POLICY, profile="codex"
    )

    selection = catalog.resolve("model-parallel", "ultra")
    compatibility_selection = catalog.resolve(
        "model-parallel", "ultra", allow_ultra=False
    )

    assert selection.model == "model-parallel"
    assert selection.effort == "ultra"
    assert selection.catalog_source == "cache"
    assert compatibility_selection == selection


def test_resolve_rejects_unknown_model_or_effort(tmp_path: Path) -> None:
    cache = tmp_path / "catalog.json"
    _write_cache(cache, fetched_at=time.time(), models=[_model()])
    catalog = model_catalog.ModelCatalog(
        cache_path=cache, policy_path=POLICY, profile="codex"
    )

    with pytest.raises(model_catalog.UnsupportedRoute, match="not present"):
        catalog.resolve("missing-model", "low")
    with pytest.raises(model_catalog.UnsupportedRoute, match="does not support"):
        catalog.resolve("model-efficient", "high")
