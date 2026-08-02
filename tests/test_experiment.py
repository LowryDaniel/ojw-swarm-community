from __future__ import annotations

import pytest

from scripts import experiment


def _standard_source() -> dict:
    return {
        "status": "completed",
        "wall_seconds": 12.5,
        "usage": {
            "input_tokens": 100,
            "cached_input_tokens": 20,
            "output_tokens": 30,
            "reasoning_output_tokens": 10,
        },
        "scores": {"total": 92.5},
    }


def _ojw_result() -> dict:
    return {
        "status": "completed",
        "usage": {
            "input_tokens": 120,
            "cached_input_tokens": 15,
            "output_tokens": 40,
            "reasoning_output_tokens": 20,
            "total_tokens": 160,
        },
        "judgment": {"verdict": "pass"},
        "model_invocations": [
            {
                "provider": "codex",
                "model": "example",
                "role": "worker",
                "effort": "medium",
                "status": "completed",
                "termination_reason": "completed",
                "duration_seconds": 7.0,
                "usage": {"input_tokens": 120, "output_tokens": 40, "total_tokens": 160},
            }
        ],
    }


def _manifest() -> dict:
    return {
        "task_id": "ojw-example",
        "created_at": "2026-08-02T12:00:00+00:00",
        "updated_at": "2026-08-02T12:00:20+00:00",
    }


def test_normalize_usage_does_not_double_count_cached_or_reasoning_tokens() -> None:
    assert experiment.normalize_usage(_standard_source()["usage"]) == {
        "input_tokens": 100,
        "cached_input_tokens": 20,
        "output_tokens": 30,
        "reasoning_output_tokens": 10,
        "total_tokens": 130,
    }


def test_records_keep_cost_unknown_until_explicitly_supplied() -> None:
    native = experiment.standard_record(
        _standard_source(),
        source_digest="native",
        case_id="case-a",
        rubric_id="rubric-1",
    )
    ojw = experiment.ojw_record(
        _ojw_result(),
        _manifest(),
        result_digest="result",
        manifest_digest="manifest",
        case_id="case-a",
        rubric_id="rubric-1",
        accuracy_score=95,
    )

    assert native["metrics"]["cost_usd"] is None
    assert native["metrics"]["accuracy_score"] == 92.5
    assert ojw["metrics"]["wall_seconds"] == 20.0
    assert ojw["quality"]["verdict"] == "pass"
    assert ojw["quality"]["model_invocations"][0]["model"] == "example"


def test_comparison_uses_ojw_minus_standard_and_keeps_unknown_values() -> None:
    native = experiment.standard_record(
        _standard_source(),
        source_digest="native",
        case_id="case-a",
        rubric_id="rubric-1",
        cost_usd=0.2,
    )
    ojw = experiment.ojw_record(
        _ojw_result(),
        _manifest(),
        result_digest="result",
        manifest_digest="manifest",
        case_id="case-a",
        rubric_id="rubric-1",
        accuracy_score=95,
        cost_usd=0.3,
    )

    comparison = experiment.compare_records(native, ojw)

    assert comparison["metrics"]["wall_seconds"]["ojw_minus_standard"] == 7.5
    assert comparison["metrics"]["total_tokens"]["ojw_minus_standard"] == 30.0
    assert comparison["metrics"]["cost_usd"]["ojw_minus_standard"] == 0.1
    assert comparison["metrics"]["accuracy_score"]["ojw_minus_standard"] == 2.5
    assert "| accuracy_score | 92.5 | 95.0 | 2.5 |" in experiment.comparison_markdown(comparison)


def test_comparison_rejects_different_rubrics() -> None:
    native = experiment.standard_record(
        _standard_source(),
        source_digest="native",
        case_id="case-a",
        rubric_id="rubric-1",
    )
    ojw = experiment.ojw_record(
        _ojw_result(),
        _manifest(),
        result_digest="result",
        manifest_digest="manifest",
        case_id="case-a",
        rubric_id="rubric-2",
    )

    with pytest.raises(experiment.ExperimentError, match="rubric_id_mismatch"):
        experiment.compare_records(native, ojw)
