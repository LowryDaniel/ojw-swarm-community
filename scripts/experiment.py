#!/usr/bin/env python3
"""Create comparable local records for standard CLI and opt-in OJW runs.

This module never calls a model.  It normalizes evidence already emitted by a
standard benchmark run or an OJW task and only compares records that declare
the same case and deterministic rubric.  Monetary cost stays unknown unless a
provider reported it elsewhere or the operator supplies it explicitly.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import tempfile
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

try:
    from .community import ROOT, CommunityError, runtime_root
except ImportError:  # direct script execution
    from community import ROOT, CommunityError, runtime_root


SCHEMA_VERSION = 1
LABEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
TOKEN_FIELDS = (
    "input_tokens",
    "cached_input_tokens",
    "output_tokens",
    "reasoning_output_tokens",
    "total_tokens",
)


class ExperimentError(ValueError):
    """An invalid or incomparable local experiment record."""


def _read_object(path: Path) -> dict[str, Any]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ExperimentError("invalid_json_evidence") from exc
    if not isinstance(raw, dict):
        raise ExperimentError("evidence_must_be_an_object")
    return raw


def _digest(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError as exc:
        raise ExperimentError("evidence_unreadable") from exc


def _label(value: str, field: str) -> str:
    if LABEL.fullmatch(value) is None:
        raise ExperimentError(f"invalid_{field}")
    return value


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    converted = float(value)
    return converted if math.isfinite(converted) and converted >= 0 else None


def _integer(value: object) -> int:
    number = _number(value)
    return int(number) if number is not None else 0


def normalize_usage(value: object) -> dict[str, int]:
    raw = value if isinstance(value, dict) else {}
    usage = {field: _integer(raw.get(field)) for field in TOKEN_FIELDS}
    if usage["total_tokens"] == 0:
        # Cached input is normally a subset of input, and reasoning output is
        # normally included in output.  Do not double-count either when a
        # provider omitted its explicit total.
        usage["total_tokens"] = usage["input_tokens"] + usage["output_tokens"]
    return usage


def _score(value: object) -> float | None:
    score = _number(value)
    if score is not None and score <= 100:
        return round(score, 4)
    if score is not None:
        raise ExperimentError("accuracy_score_must_be_between_0_and_100")
    return None


def _timestamp() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def _parse_time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(UTC)


def _ojw_duration(manifest: dict[str, Any], result: dict[str, Any]) -> float | None:
    start = _parse_time(manifest.get("created_at"))
    end = _parse_time(manifest.get("updated_at"))
    if start is not None and end is not None and end >= start:
        return round((end - start).total_seconds(), 3)
    invocations = result.get("model_invocations")
    if isinstance(invocations, list):
        durations = [
            duration
            for item in invocations
            if isinstance(item, dict)
            for duration in [_number(item.get("duration_seconds"))]
            if duration is not None
        ]
        if durations:
            return round(sum(durations), 3)
    return None


def standard_record(
    source: dict[str, Any],
    *,
    source_digest: str,
    case_id: str,
    rubric_id: str,
    cost_usd: float | None = None,
) -> dict[str, Any]:
    """Normalize one existing standard CLI benchmark result."""

    case_id = _label(case_id, "case_id")
    rubric_id = _label(rubric_id, "rubric_id")
    cost = _number(cost_usd)
    if cost_usd is not None and cost is None:
        raise ExperimentError("invalid_cost_usd")
    scores = source.get("scores")
    score = _score(scores.get("total") if isinstance(scores, dict) else None)
    return {
        "schema_version": SCHEMA_VERSION,
        "recorded_at": _timestamp(),
        "mode": "standard",
        "case_id": case_id,
        "rubric_id": rubric_id,
        "source": {"kind": "standard_cli_run", "sha256": source_digest},
        "metrics": {
            "completion_status": str(source.get("status", "unknown")),
            "wall_seconds": _number(source.get("wall_seconds")),
            "usage": normalize_usage(source.get("usage")),
            "cost_usd": cost,
            "accuracy_score": score,
        },
        "quality": {
            "deterministic_rubric": score is not None,
            "verdict": None,
        },
    }


def _invocation_summary(value: object) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    summaries: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        summaries.append(
            {
                "provider": str(item.get("provider", "unknown")),
                "model": str(item.get("model", "unknown")),
                "role": str(item.get("role", "unknown")),
                "effort": str(item.get("effort", "unknown")),
                "status": str(item.get("status", "unknown")),
                "termination_reason": str(item.get("termination_reason", "unknown")),
                "duration_seconds": _number(item.get("duration_seconds")),
                "usage": normalize_usage(item.get("usage")),
            }
        )
    return summaries


def ojw_record(
    result: dict[str, Any],
    manifest: dict[str, Any],
    *,
    result_digest: str,
    manifest_digest: str,
    case_id: str,
    rubric_id: str,
    accuracy_score: float | None = None,
    cost_usd: float | None = None,
) -> dict[str, Any]:
    """Normalize an existing OJW task result without exposing its task content."""

    case_id = _label(case_id, "case_id")
    rubric_id = _label(rubric_id, "rubric_id")
    score = _score(accuracy_score)
    cost = _number(cost_usd)
    if cost_usd is not None and cost is None:
        raise ExperimentError("invalid_cost_usd")
    judgment = result.get("judgment")
    judgment = judgment if isinstance(judgment, dict) else {}
    return {
        "schema_version": SCHEMA_VERSION,
        "recorded_at": _timestamp(),
        "mode": "ojw",
        "case_id": case_id,
        "rubric_id": rubric_id,
        "source": {
            "kind": "ojw_task",
            "task_id": str(manifest.get("task_id", "unknown")),
            "result_sha256": result_digest,
            "manifest_sha256": manifest_digest,
        },
        "metrics": {
            "completion_status": str(result.get("status", manifest.get("status", "unknown"))),
            "wall_seconds": _ojw_duration(manifest, result),
            "usage": normalize_usage(result.get("usage")),
            "cost_usd": cost,
            "accuracy_score": score,
        },
        "quality": {
            "deterministic_rubric": score is not None,
            "verdict": judgment.get("verdict") if isinstance(judgment.get("verdict"), str) else None,
            "model_invocations": _invocation_summary(result.get("model_invocations")),
        },
    }


def _metric(record: Mapping[str, Any], key: str) -> float | int | None:
    metrics = record.get("metrics")
    if not isinstance(metrics, dict):
        return None
    if key == "total_tokens":
        usage = metrics.get("usage")
        return _integer(usage.get("total_tokens")) if isinstance(usage, dict) else None
    value = metrics.get(key)
    return _number(value)


def _comparison_entry(standard: Mapping[str, Any], ojw: Mapping[str, Any], key: str) -> dict[str, Any]:
    baseline = _metric(standard, key)
    candidate = _metric(ojw, key)
    delta: float | int | None = None
    if baseline is not None and candidate is not None:
        delta = round(float(candidate) - float(baseline), 4)
    return {"standard": baseline, "ojw": candidate, "ojw_minus_standard": delta}


def compare_records(standard: dict[str, Any], ojw: dict[str, Any]) -> dict[str, Any]:
    """Compare like-for-like records and preserve unknowns rather than estimating."""

    if standard.get("mode") != "standard" or ojw.get("mode") != "ojw":
        raise ExperimentError("records_must_be_standard_and_ojw")
    if standard.get("case_id") != ojw.get("case_id"):
        raise ExperimentError("case_id_mismatch")
    if standard.get("rubric_id") != ojw.get("rubric_id"):
        raise ExperimentError("rubric_id_mismatch")
    return {
        "schema_version": SCHEMA_VERSION,
        "case_id": standard["case_id"],
        "rubric_id": standard["rubric_id"],
        "comparison_basis": (
            "OJW minus standard. Null means the provider/runtime did not report the metric or "
            "the operator did not supply a comparable value."
        ),
        "metrics": {
            key: _comparison_entry(standard, ojw, key)
            for key in ("wall_seconds", "total_tokens", "cost_usd", "accuracy_score")
        },
        "quality": {
            "standard_status": standard.get("metrics", {}).get("completion_status"),
            "ojw_status": ojw.get("metrics", {}).get("completion_status"),
            "standard_verdict": standard.get("quality", {}).get("verdict"),
            "ojw_verdict": ojw.get("quality", {}).get("verdict"),
        },
    }


def comparison_markdown(comparison: Mapping[str, Any]) -> str:
    metrics = comparison.get("metrics")
    metrics = metrics if isinstance(metrics, dict) else {}
    lines = [
        f"# OJW comparison: {comparison.get('case_id', 'unknown')}",
        "",
        f"Rubric: {comparison.get('rubric_id', 'unknown')}",
        "",
        "| Metric | Standard | OJW | OJW minus standard |",
        "| --- | ---: | ---: | ---: |",
    ]
    for key in ("wall_seconds", "total_tokens", "cost_usd", "accuracy_score"):
        value = metrics.get(key)
        value = value if isinstance(value, dict) else {}
        lines.append(
            f"| {key} | {value.get('standard')} | {value.get('ojw')} | "
            f"{value.get('ojw_minus_standard')} |"
        )
    lines.extend(
        [
            "",
            "A null value is unknown, not zero. Accuracy is reported only when both runs use "
            "the same deterministic rubric.",
            "",
        ]
    )
    return "\n".join(lines)


def _atomic_write(path: Path, payload: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def write_record(record: Mapping[str, Any], output_dir: Path, stem: str) -> Path:
    destination = output_dir / f"{stem}.json"
    _atomic_write(destination, json.dumps(record, indent=2, sort_keys=True) + "\n")
    return destination


def write_text(path: Path, payload: str) -> Path:
    """Persist a local, non-secret companion report atomically."""

    _atomic_write(path, payload)
    return path


def _output_dir(value: Path | None) -> Path:
    return value.expanduser().resolve() if value is not None else runtime_root(ROOT) / "experiments"


def _task_paths(args: argparse.Namespace) -> tuple[Path, Path]:
    if args.task_dir is not None:
        directory = args.task_dir.expanduser().resolve()
    else:
        directory = runtime_root(ROOT) / "tasks" / args.task_id
    return directory / "result.json", directory / "manifest.json"


def _cost_argument(value: str) -> float:
    try:
        cost = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("cost must be a non-negative number") from exc
    if not math.isfinite(cost) or cost < 0:
        raise argparse.ArgumentTypeError("cost must be a non-negative number")
    return cost


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    standard_parser = commands.add_parser("record-native", help="normalize a standard CLI run")
    standard_parser.add_argument("--input", required=True, type=Path)
    standard_parser.add_argument("--case-id", required=True)
    standard_parser.add_argument("--rubric-id", required=True)
    standard_parser.add_argument("--cost-usd", type=_cost_argument)
    standard_parser.add_argument("--output-dir", type=Path)
    ojw_parser = commands.add_parser("record-ojw", help="normalize a completed OJW task")
    task_group = ojw_parser.add_mutually_exclusive_group(required=True)
    task_group.add_argument("--task-id")
    task_group.add_argument("--task-dir", type=Path)
    ojw_parser.add_argument("--case-id", required=True)
    ojw_parser.add_argument("--rubric-id", required=True)
    ojw_parser.add_argument("--accuracy-score", type=float)
    ojw_parser.add_argument("--cost-usd", type=_cost_argument)
    ojw_parser.add_argument("--output-dir", type=Path)
    compare_parser = commands.add_parser("compare", help="compare two normalized records")
    compare_parser.add_argument("--standard-record", required=True, type=Path)
    compare_parser.add_argument("--ojw-record", required=True, type=Path)
    compare_parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args(argv)

    try:
        if args.command == "record-native":
            source_path = args.input.expanduser().resolve()
            record = standard_record(
                _read_object(source_path),
                source_digest=_digest(source_path),
                case_id=args.case_id,
                rubric_id=args.rubric_id,
                cost_usd=args.cost_usd,
            )
            path = write_record(
                record,
                _output_dir(args.output_dir),
                f"{record['case_id']}--standard",
            )
            print(json.dumps({"record": str(path), "mode": "standard"}, indent=2, sort_keys=True))
            return 0
        if args.command == "record-ojw":
            result_path, manifest_path = _task_paths(args)
            record = ojw_record(
                _read_object(result_path),
                _read_object(manifest_path),
                result_digest=_digest(result_path),
                manifest_digest=_digest(manifest_path),
                case_id=args.case_id,
                rubric_id=args.rubric_id,
                accuracy_score=args.accuracy_score,
                cost_usd=args.cost_usd,
            )
            path = write_record(
                record,
                _output_dir(args.output_dir),
                f"{record['case_id']}--ojw",
            )
            print(json.dumps({"record": str(path), "mode": "ojw"}, indent=2, sort_keys=True))
            return 0
        if args.command == "compare":
            comparison = compare_records(
                _read_object(args.standard_record.expanduser().resolve()),
                _read_object(args.ojw_record.expanduser().resolve()),
            )
            output = _output_dir(args.output_dir)
            stem = f"{comparison['case_id']}--comparison"
            json_path = write_record(comparison, output, stem)
            markdown_path = output / f"{stem}.md"
            _atomic_write(markdown_path, comparison_markdown(comparison))
            print(
                json.dumps(
                    {"comparison": str(json_path), "markdown": str(markdown_path)},
                    indent=2,
                    sort_keys=True,
                )
            )
            return 0
    except (CommunityError, ExperimentError) as exc:
        print(json.dumps({"status": "refused", "reason": str(exc)}, indent=2, sort_keys=True))
        return 2
    raise AssertionError(f"unhandled command: {args.command}")


if __name__ == "__main__":
    raise SystemExit(main())
