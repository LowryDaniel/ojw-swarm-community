from __future__ import annotations

import copy
import json

from scripts import model_effort_benchmark as benchmark


def test_primary_gold_scores_100() -> None:
    scores = benchmark.score_response(copy.deepcopy(benchmark.PRIMARY_GOLD), benchmark.PRIMARY_GOLD)

    assert scores["total"] == 100.0
    assert scores == {
        "mechanical": 10.0,
        "coding": 20.0,
        "diagnosis": 20.0,
        "security": 20.0,
        "architecture": 10.0,
        "routing": 20.0,
        "total": 100.0,
    }


def test_holdout_gold_scores_100() -> None:
    scores = benchmark.score_response(copy.deepcopy(benchmark.HOLDOUT_GOLD), benchmark.HOLDOUT_GOLD)

    assert scores["total"] == 100.0


def test_scorer_penalizes_false_positive_and_route_error() -> None:
    response = copy.deepcopy(benchmark.PRIMARY_GOLD)
    response["security"]["findings"].append("csrf")
    response["routing"][3]["gate"] = "unsafe_override"

    scores = benchmark.score_response(response, benchmark.PRIMARY_GOLD)

    assert 0 < scores["security"] < 20
    assert scores["routing"] == 19.5
    assert scores["total"] < 100


def test_parse_usage_uses_turn_completed_event() -> None:
    stream = "\n".join(
        [
            json.dumps({"type": "turn.started"}),
            "not-json",
            json.dumps(
                {
                    "type": "turn.completed",
                    "usage": {
                        "input_tokens": 100,
                        "cached_input_tokens": 40,
                        "output_tokens": 25,
                        "reasoning_output_tokens": 9,
                    },
                }
            ),
        ]
    )

    assert benchmark.parse_usage(stream) == {
        "input_tokens": 100,
        "cached_input_tokens": 40,
        "output_tokens": 25,
        "reasoning_output_tokens": 9,
    }


def test_parse_agent_response_uses_structured_message() -> None:
    expected = copy.deepcopy(benchmark.PRIMARY_GOLD)
    stream = "\n".join(
        [
            json.dumps({"type": "turn.started"}),
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {
                        "type": "agent_message",
                        "text": json.dumps(expected),
                    },
                }
            ),
        ]
    )

    assert benchmark.parse_agent_response(stream) == expected


def test_command_forces_model_effort_read_only_and_ephemeral(tmp_path) -> None:
    output = tmp_path / "response.json"

    command = benchmark.build_command("codex", "gpt-5.6-terra", "xhigh", output)

    assert command[:2] == ["codex", "exec"]
    assert command[command.index("--model") + 1] == "gpt-5.6-terra"
    assert 'model_reasoning_effort="xhigh"' in command
    assert command[command.index("--sandbox") + 1] == "read-only"
    assert "--ephemeral" in command
    assert "--ignore-user-config" in command
    assert command[-1] == "-"


def test_matrix_covers_every_live_supported_gpt56_combination_once() -> None:
    matrix = benchmark.MODEL_EFFORT_MATRIX

    assert len(matrix) == 17
    assert len(set(matrix)) == len(matrix)
    assert ("gpt-5.6-luna", "max") in matrix
    assert ("gpt-5.6-luna", "ultra") not in matrix
    assert ("gpt-5.6-terra", "ultra") in matrix
    assert ("gpt-5.6-sol", "ultra") in matrix
