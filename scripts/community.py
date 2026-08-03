#!/usr/bin/env python3
"""Safe, local entry point for a community OJW checkout.

The release wrapper deliberately keeps OJW opt-in.  It stores its switches,
task state, provider observations, and comparison records below this checkout
instead of using an installed ~/.codex/ojw runtime.  It does not configure
or invoke a provider until the user explicitly enables OJW and dispatches a
packet.  Comparison capture is an independent local switch and defaults off.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

try:
    from .provider_gateway import ProviderGateway, ProviderRegistry
    from .provider_onboarding import onboarding_guidance
    from .provider_seating import ProviderSeatPlanner
except ImportError:  # direct script execution
    from provider_gateway import ProviderGateway, ProviderRegistry
    from provider_onboarding import onboarding_guidance
    from provider_seating import ProviderSeatPlanner


ROOT = Path(__file__).resolve().parents[1]
MODE_ENVIRONMENT = "OJW_COMMUNITY_MODE"
RUNTIME_ENVIRONMENT = "OJW_COMMUNITY_RUNTIME_DIR"
VALID_MODES = frozenset({"on", "off"})
COMPARISON_FILENAME = "community-comparison.json"
ATTESTATION_FILENAME = "provider-attestations.local.json"
COMPARISON_LABEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
REFUSAL_GUIDANCE: dict[str, tuple[str, str]] = {
    "community_mode_off": (
        "OJW is off, so this wrapper did not dispatch a task.",
        "Run python3 -m scripts.community mode on to opt in.",
    ),
    "no_supported_control_cli_found": (
        "No supported Codex or Claude CLI is available for an OJW control-plane task.",
        "Install and sign in to one CLI, then run python3 -m scripts.community doctor --human.",
    ),
    "not_an_ojw_checkout": (
        "This command was not run from a valid OJW community checkout.",
        "Run it from the cloned repository, or pass --root PATH_TO_OJW.",
    ),
    "no_payment_method_confirmation_required": (
        "OJW needs your explicit confirmation before it can use an optional advisory key.",
        "Verify the account has no payment method, then add --confirm-no-payment-method.",
    ),
    "provider_not_reviewed_advisory_gateway": (
        "That provider is not a reviewed advisory gateway in this release.",
        "Run python3 -m scripts.community onboarding --human to see supported options.",
    ),
}


class CommunityError(RuntimeError):
    """A safe, user-correctable release-wrapper refusal."""


def _json(payload: Mapping[str, Any]) -> str:
    return json.dumps(payload, indent=2, sort_keys=True)


def refusal_payload(reason: str) -> dict[str, str]:
    """Return a stable refusal code with a user-correctable explanation."""

    message, next_step = REFUSAL_GUIDANCE.get(
        reason,
        (
            f"OJW stopped safely: {reason.replace('_', ' ')}.",
            "Run python3 -m scripts.community doctor --human, then see QUICKSTART.md.",
        ),
    )
    return {
        "status": "refused",
        "reason": reason,
        "message": message,
        "next": next_step,
    }


def _mode_label(report: Mapping[str, Any]) -> str:
    mode = report.get("mode")
    if isinstance(mode, Mapping) and mode.get("mode") == "on":
        return "ON"
    return "OFF"


def _string_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]


def _render_human_doctor(report: Mapping[str, Any]) -> str:
    control_profiles = report.get("control_profiles")
    control_profiles = control_profiles if isinstance(control_profiles, Mapping) else {}
    available = control_profiles.get("available")
    available = available if isinstance(available, Mapping) else {}
    found = [name.title() for name in ("codex", "claude") if available.get(name) is True]
    selected = control_profiles.get("automatic_selection")
    platform_report = report.get("platform")
    platform_report = platform_report if isinstance(platform_report, Mapping) else {}

    lines = [
        "OJW community readiness",
        f"Safe default: OJW is {_mode_label(report)}. Normal Codex and Claude use is unchanged.",
    ]
    if found:
        lines.append(f"Control CLI found: {', '.join(found)}.")
        if isinstance(selected, str):
            lines.append(f"Automatic control selection: {selected}.")
        lines.append("Complete that CLI's sign-in flow before dispatching an OJW task.")
    else:
        lines.append("No Codex or Claude CLI was found.")
        lines.append("Install and sign in to one CLI, then run this command again.")
    verifier = platform_report.get("isolated_proposal_verifier")
    if verifier == "available":
        lines.append("Proposal verifier: available on this macOS checkout.")
    else:
        lines.append(
            "Proposal verifier: read-only packets are supported; proposal verification fails closed here."
        )
    lines.extend(
        [
            "Optional API keys are not required and can never become control-plane seats.",
            "Next: run `python3 -m scripts.community mode on` only when you want OJW for an explicit packet.",
        ]
    )
    return "\n".join(lines)


def _render_human_onboarding(report: Mapping[str, Any]) -> str:
    detected = _string_list(report.get("credential_detected_provider_ids"))
    ready = _string_list(report.get("ready_provider_ids"))
    providers = report.get("providers")
    providers = providers if isinstance(providers, list) else []
    signup_pages: list[str] = []
    for provider in providers:
        if not isinstance(provider, Mapping):
            continue
        identifier = provider.get("id")
        signup_url = provider.get("signup_url")
        if isinstance(identifier, str) and isinstance(signup_url, str):
            signup_pages.append(f"{identifier}: {signup_url}")
    lines = [
        "Optional advisory API setup",
        "API keys are optional. They never control routing, coding, verification, or judgment.",
    ]
    if ready:
        lines.append(f"Ready advisory providers: {', '.join(ready)}.")
        lines.append("They are available only for explicitly allowed advisory work.")
    elif detected:
        providers = ", ".join(detected)
        lines.append(
            f"Detected optional keys for: {providers}. Keys are not shown or sent anywhere."
        )
        lines.append("Check each account has no payment method or paid fallback before opting in.")
        for provider in detected:
            lines.append(
                "Then run: "
                f"`python3 -m scripts.community attest {provider} --confirm-no-payment-method`"
            )
    else:
        lines.append("No optional advisory key was detected. You can skip this setup entirely.")
        lines.append(
            "To add one later, copy config/.env.example to config/.env and keep it uncommitted."
        )
    if signup_pages:
        lines.append("Reviewed provider sign-up pages:")
        lines.extend(f"- {page}" for page in signup_pages)
    lines.append(
        "Next: run `python3 -m scripts.community seats --human` for a recommendation only."
    )
    return "\n".join(lines)


def _render_human_seats(report: Mapping[str, Any]) -> str:
    seats = report.get("seats")
    seats = seats if isinstance(seats, Mapping) else {}
    lines = [
        "Recommended OJW stack (recommendation only)",
        "This command does not change configuration, enable a provider, or dispatch work.",
    ]
    for name in ("driver", "worker", "judge"):
        seat = seats.get(name)
        seat = seat if isinstance(seat, Mapping) else {}
        provider = seat.get("provider") if isinstance(seat.get("provider"), str) else "none"
        reason = seat.get("reason") if isinstance(seat.get("reason"), str) else "not selected"
        lines.append(f"{name.title()}: {provider} ({reason.replace('_', ' ')}).")
    fanout = seats.get("fanout")
    fanout = fanout if isinstance(fanout, Mapping) else {}
    provider = fanout.get("provider") if isinstance(fanout.get("provider"), str) else None
    if provider is None:
        lines.append("Advisory fanout: none until a reviewed provider is locally attested.")
    else:
        lines.append(f"Advisory fanout: {provider} (advisory work only).")
    lines.append("Next: start with a read-only packet when OJW is on.")
    return "\n".join(lines)


def render_human_report(command: str, report: Mapping[str, Any]) -> str:
    """Render the safe inspection commands for people while retaining JSON by default."""

    renderers = {
        "doctor": _render_human_doctor,
        "onboarding": _render_human_onboarding,
        "seats": _render_human_seats,
    }
    try:
        return renderers[command](report)
    except KeyError as exc:
        raise ValueError(f"unsupported human report: {command}") from exc


def _is_within(candidate: Path, parent: Path) -> bool:
    try:
        candidate.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def resolve_root(value: Path | None = None) -> Path:
    root = (value or ROOT).expanduser().resolve()
    if not (root / "config" / "providers.json").is_file():
        raise CommunityError("not_an_ojw_checkout")
    return root


def runtime_root(
    root: Path,
    environment: Mapping[str, str] | None = None,
) -> Path:
    """Return the release-local runtime and reject the installed Codex runtime."""

    env = os.environ if environment is None else environment
    supplied = env.get(RUNTIME_ENVIRONMENT)
    candidate = (
        Path(supplied).expanduser()
        if isinstance(supplied, str) and supplied.strip()
        else root / ".ojw-runtime"
    ).resolve()
    if _is_within(candidate, Path.home() / ".codex"):
        raise CommunityError("community_runtime_must_not_use_installed_codex_runtime")
    return candidate


def _mode_path(root: Path, environment: Mapping[str, str] | None = None) -> Path:
    return runtime_root(root, environment) / "community-mode.json"


def _read_mode(path: Path) -> str | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    mode = payload.get("mode") if isinstance(payload, dict) else None
    return mode if isinstance(mode, str) and mode in VALID_MODES else None


def mode_state(
    root: Path,
    environment: Mapping[str, str] | None = None,
) -> dict[str, str]:
    env = os.environ if environment is None else environment
    override = env.get(MODE_ENVIRONMENT)
    if override is not None:
        if override not in VALID_MODES:
            raise CommunityError("invalid_OJW_COMMUNITY_MODE")
        return {"mode": override, "source": "environment"}
    persisted = _read_mode(_mode_path(root, env))
    if persisted is not None:
        return {"mode": persisted, "source": "local_state"}
    return {"mode": "off", "source": "safe_default"}


def set_mode(
    root: Path,
    mode: str,
    environment: Mapping[str, str] | None = None,
) -> dict[str, str]:
    if mode not in VALID_MODES:
        raise CommunityError("invalid_mode")
    path = _mode_path(root, environment)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary_name = tempfile.mkstemp(prefix=".community-mode.", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"schema_version": 1, "mode": mode}, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return {"mode": mode, "source": "local_state"}


def _comparison_path(root: Path, environment: Mapping[str, str] | None = None) -> Path:
    return runtime_root(root, environment) / COMPARISON_FILENAME


def _comparison_label(value: str | None, field: str) -> str:
    if not isinstance(value, str) or COMPARISON_LABEL.fullmatch(value) is None:
        raise CommunityError(f"invalid_{field}")
    return value


def _read_comparison(path: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("enabled"), bool):
        return None
    session = payload.get("session")
    if session is not None and not isinstance(session, dict):
        return None
    return {
        "schema_version": 1,
        "enabled": payload["enabled"],
        "session": session,
    }


def _write_comparison(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary_name = tempfile.mkstemp(prefix=".community-comparison.", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def comparison_state(
    root: Path,
    environment: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    stored = _read_comparison(_comparison_path(root, environment))
    if stored is None:
        return {"enabled": False, "source": "safe_default", "session": None}
    return {
        "enabled": stored["enabled"],
        "source": "local_state",
        "session": stored["session"],
    }


def set_comparison(
    root: Path,
    value: str,
    *,
    case_id: str | None = None,
    rubric_id: str | None = None,
    environment: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    if value not in VALID_MODES:
        raise CommunityError("invalid_comparison_mode")
    path = _comparison_path(root, environment)
    existing = _read_comparison(path)
    if value == "off":
        if existing is None:
            return {"enabled": False, "source": "safe_default", "session": None}
        existing["enabled"] = False
        _write_comparison(path, existing)
        return comparison_state(root, environment)

    timestamp = datetime.now(UTC).replace(microsecond=0).isoformat()
    session = {
        "session_id": f"comparison-{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:8]}",
        "case_id": _comparison_label(case_id, "case_id"),
        "rubric_id": _comparison_label(rubric_id, "rubric_id"),
        "started_at": timestamp,
        "standard_record": None,
        "ojw_record": None,
        "pending_ojw_tasks": [],
    }
    _write_comparison(path, {"schema_version": 1, "enabled": True, "session": session})
    return comparison_state(root, environment)


def _experiment_module() -> Any:
    try:
        from . import experiment
    except ImportError:
        import experiment

    return experiment


def _active_comparison(
    root: Path,
    environment: Mapping[str, str] | None = None,
) -> tuple[Path, dict[str, Any], dict[str, Any]]:
    path = _comparison_path(root, environment)
    stored = _read_comparison(path)
    if stored is None:
        raise CommunityError("comparison_session_missing")
    session = stored.get("session")
    if not isinstance(session, dict):
        raise CommunityError("invalid_comparison_session")
    for field in ("session_id", "case_id", "rubric_id"):
        _comparison_label(session.get(field), field)
    if stored.get("enabled") is not True:
        raise CommunityError("comparison_mode_off")
    return path, stored, session


def _saved_comparison(
    root: Path,
    environment: Mapping[str, str] | None = None,
) -> tuple[Path, dict[str, Any], dict[str, Any]]:
    path = _comparison_path(root, environment)
    stored = _read_comparison(path)
    if stored is None:
        raise CommunityError("comparison_session_missing")
    session = stored.get("session")
    if not isinstance(session, dict):
        raise CommunityError("invalid_comparison_session")
    for field in ("session_id", "case_id", "rubric_id"):
        _comparison_label(session.get(field), field)
    return path, stored, session


def _comparison_directory(
    root: Path,
    session: Mapping[str, Any],
    environment: Mapping[str, str] | None = None,
) -> Path:
    return runtime_root(root, environment) / "experiments" / _comparison_label(
        session.get("session_id"),
        "session_id",
    )


def _read_evidence(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.expanduser().resolve().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CommunityError("invalid_comparison_evidence") from exc
    if not isinstance(payload, dict):
        raise CommunityError("comparison_evidence_must_be_object")
    return payload


def _evidence_digest(path: Path) -> str:
    try:
        return hashlib.sha256(path.expanduser().resolve().read_bytes()).hexdigest()
    except OSError as exc:
        raise CommunityError("comparison_evidence_unreadable") from exc


def capture_standard_comparison(
    root: Path,
    *,
    source_path: Path,
    cost_usd: float | None = None,
    environment: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Store one explicit native baseline for the active local comparison."""

    path, stored, session = _active_comparison(root, environment)
    experiment = _experiment_module()
    try:
        record = experiment.standard_record(
            _read_evidence(source_path),
            source_digest=_evidence_digest(source_path),
            case_id=_comparison_label(session.get("case_id"), "case_id"),
            rubric_id=_comparison_label(session.get("rubric_id"), "rubric_id"),
            cost_usd=cost_usd,
        )
    except experiment.ExperimentError as exc:
        raise CommunityError(str(exc)) from exc
    destination = experiment.write_record(
        record,
        _comparison_directory(root, session, environment),
        "standard",
    )
    session["standard_record"] = str(destination)
    stored["session"] = session
    _write_comparison(path, stored)
    return {"record": str(destination), "mode": "standard"}


def _comparison_record_path(
    root: Path,
    session: Mapping[str, Any],
    value: object,
    environment: Mapping[str, str] | None = None,
) -> Path:
    if not isinstance(value, str) or not value:
        raise CommunityError("comparison_inputs_incomplete")
    candidate = Path(value).expanduser().resolve()
    if not _is_within(candidate, _comparison_directory(root, session, environment)):
        raise CommunityError("comparison_record_outside_local_session")
    return candidate


def capture_ojw_comparison(
    root: Path,
    *,
    task_id: str,
    accuracy_score: float | None = None,
    cost_usd: float | None = None,
    environment: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Store one completed local OJW task for the active comparison session."""

    task_id = _comparison_label(task_id, "task_id")
    path, stored, session = _active_comparison(root, environment)
    task_directory = runtime_root(root, environment) / "tasks" / task_id
    result_path = task_directory / "result.json"
    manifest_path = task_directory / "manifest.json"
    experiment = _experiment_module()
    try:
        record = experiment.ojw_record(
            _read_evidence(result_path),
            _read_evidence(manifest_path),
            result_digest=_evidence_digest(result_path),
            manifest_digest=_evidence_digest(manifest_path),
            case_id=_comparison_label(session.get("case_id"), "case_id"),
            rubric_id=_comparison_label(session.get("rubric_id"), "rubric_id"),
            accuracy_score=accuracy_score,
            cost_usd=cost_usd,
        )
    except experiment.ExperimentError as exc:
        raise CommunityError(str(exc)) from exc
    destination = experiment.write_record(
        record,
        _comparison_directory(root, session, environment),
        "ojw",
    )
    session["ojw_record"] = str(destination)
    pending = session.get("pending_ojw_tasks")
    if isinstance(pending, list):
        session["pending_ojw_tasks"] = [item for item in pending if item != task_id]
    stored["session"] = session
    _write_comparison(path, stored)
    return {"record": str(destination), "mode": "ojw", "task_id": task_id}


def comparison_report(
    root: Path,
    *,
    environment: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Write a comparison from the current session even after capture is disabled."""

    _, _, session = _saved_comparison(root, environment)
    standard_path = _comparison_record_path(
        root,
        session,
        session.get("standard_record"),
        environment,
    )
    ojw_path = _comparison_record_path(
        root,
        session,
        session.get("ojw_record"),
        environment,
    )
    experiment = _experiment_module()
    try:
        comparison = experiment.compare_records(
            _read_evidence(standard_path),
            _read_evidence(ojw_path),
        )
    except experiment.ExperimentError as exc:
        raise CommunityError(str(exc)) from exc
    directory = _comparison_directory(root, session, environment)
    json_path = experiment.write_record(comparison, directory, "comparison")
    markdown_path = directory / "comparison.md"
    experiment.write_text(markdown_path, experiment.comparison_markdown(comparison))
    return {"comparison": str(json_path), "markdown": str(markdown_path)}


def refresh_comparison(
    root: Path,
    *,
    environment: Mapping[str, str] | None = None,
) -> dict[str, list[str]]:
    """Collect a previously dispatched OJW task once its local result exists."""

    _, _, session = _active_comparison(root, environment)
    pending = session.get("pending_ojw_tasks")
    pending = pending if isinstance(pending, list) else []
    captured: list[str] = []
    for value in pending:
        if not isinstance(value, str):
            continue
        current = comparison_state(root, environment)
        current_session = current.get("session")
        if not isinstance(current_session, dict) or isinstance(current_session.get("ojw_record"), str):
            break
        task_id = _comparison_label(value, "task_id")
        task_directory = runtime_root(root, environment) / "tasks" / task_id
        if not (task_directory / "result.json").is_file() or not (task_directory / "manifest.json").is_file():
            continue
        capture_ojw_comparison(root, task_id=task_id, environment=environment)
        captured.append(task_id)
    final = comparison_state(root, environment)
    final_session = final.get("session")
    final_pending = final_session.get("pending_ojw_tasks") if isinstance(final_session, dict) else []
    return {
        "captured_task_ids": captured,
        "pending_task_ids": final_pending if isinstance(final_pending, list) else [],
    }


def _policy(root: Path) -> dict[str, Any]:
    try:
        payload = json.loads((root / "config" / "model-routing-policy.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CommunityError("invalid_model_routing_policy") from exc
    if not isinstance(payload, dict):
        raise CommunityError("invalid_model_routing_policy")
    return payload


def select_profile(
    root: Path,
    requested: str,
    *,
    which: Any = shutil.which,
) -> str:
    """Choose only an installed local control CLI; API-key gateways never qualify."""

    if requested not in {"auto", "codex", "claude"}:
        raise CommunityError("invalid_routing_profile")
    policy = _policy(root)
    profiles = policy.get("profiles")
    if not isinstance(profiles, dict):
        raise CommunityError("invalid_model_routing_policy")
    candidates = (
        [requested]
        if requested != "auto"
        else [str(policy.get("active_profile", "")), "codex", "claude"]
    )
    seen: set[str] = set()
    for profile in candidates:
        if profile in seen:
            continue
        seen.add(profile)
        definition = profiles.get(profile)
        executable = "codex" if profile == "codex" else "claude" if profile == "claude" else None
        if not isinstance(definition, dict) or executable is None:
            continue
        if which(executable):
            return profile
    raise CommunityError("no_supported_control_cli_found")


def _registry(
    root: Path,
    *,
    environment: Mapping[str, str] | None = None,
    include_dotenv: bool = False,
    include_local_attestations: bool = True,
) -> ProviderRegistry:
    config = root / "config"
    return ProviderRegistry(
        config / "providers.json",
        known_providers_path=config / "known-providers.json",
        attestation_path=(
            config / ATTESTATION_FILENAME
            if include_local_attestations
            else config / ".provider-attestations.disabled"
        ),
        environment=environment if environment is not None else {},
        dotenv_path=(config / ".env") if include_dotenv else None,
    )


def _attestation_path(root: Path) -> Path:
    return root / "config" / ATTESTATION_FILENAME


def _read_attestations(path: Path) -> dict[str, Any]:
    try:
        path.lstat()
    except FileNotFoundError:
        return {"schema_version": 1, "providers": {}}
    except OSError as exc:
        raise CommunityError("invalid_local_provider_attestations") from exc
    if path.is_symlink() or not path.is_file():
        raise CommunityError("invalid_local_provider_attestations")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CommunityError("invalid_local_provider_attestations") from exc
    if (
        not isinstance(payload, dict)
        or payload.get("schema_version") != 1
        or not isinstance(payload.get("providers"), dict)
    ):
        raise CommunityError("invalid_local_provider_attestations")
    return payload


def _write_attestations(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary_name = tempfile.mkstemp(prefix=".provider-attestations.", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def attest_provider(
    root: Path,
    *,
    provider: str,
    confirmed_no_payment_method: bool,
    valid_days: int = 30,
) -> dict[str, Any]:
    """Persist one explicit, expiring user confirmation without touching keys."""

    root = resolve_root(root)
    if confirmed_no_payment_method is not True:
        raise CommunityError("no_payment_method_confirmation_required")
    if (
        not isinstance(valid_days, int)
        or isinstance(valid_days, bool)
        or not 1 <= valid_days <= 31
    ):
        raise CommunityError("invalid_attestation_valid_days")
    try:
        registry = _registry(
            root,
            environment={},
            include_dotenv=False,
            include_local_attestations=False,
        )
    except ValueError as exc:
        raise CommunityError("invalid_provider_registry") from exc
    if provider not in registry.gateway_names():
        raise CommunityError("provider_not_reviewed_advisory_gateway")
    config = registry.provider(provider)
    base_attestation = config.get("free_tier_attestation")
    if (
        config.get("trust_tier") != "advisory"
        or not isinstance(base_attestation, dict)
        or base_attestation.get("basis") != "per_user_attestation_required"
    ):
        raise CommunityError("provider_not_reviewed_advisory_gateway")
    path = _attestation_path(root)
    payload = _read_attestations(path)
    providers = payload["providers"]
    providers[provider] = {
        "basis": "user_attested_no_payment_method",
        "verified_at": datetime.now(UTC).date().isoformat(),
        "valid_days": valid_days,
    }
    _write_attestations(path, payload)
    return {
        "schema_version": 1,
        "provider": provider,
        "valid_days": valid_days,
        "attestation_path": str(path),
        "message": "Local advisory attestation saved; it does not enable a control-plane role.",
    }


def doctor_report(
    root: Path,
    *,
    environment: Mapping[str, str] | None = None,
    which: Any = shutil.which,
) -> dict[str, Any]:
    """Inspect local prerequisites without reading credentials or invoking providers."""

    env = os.environ if environment is None else environment
    root = resolve_root(root)
    registry = _registry(root, environment={}, include_dotenv=False)
    system = platform.system()
    sandbox = Path("/usr/bin/sandbox-exec")
    available_profiles: dict[str, bool] = {
        "codex": bool(which("codex")),
        "claude": bool(which("claude")),
    }
    try:
        automatic_profile: str | None = select_profile(root, "auto", which=which)
    except CommunityError:
        automatic_profile = None
    return {
        "schema_version": 1,
        "network_calls": False,
        "mode": mode_state(root, env),
        "comparison": comparison_state(root, env),
        "runtime_root": str(runtime_root(root, env)),
        "installed_codex_runtime_isolated": True,
        "python": {"version": list(sys.version_info[:3]), "minimum_supported": [3, 10]},
        "platform": {
            "system": system,
            "isolated_proposal_verifier": (
                "available"
                if system == "Darwin" and sandbox.is_file()
                else "fails_closed_outside_macos_sandbox"
            ),
        },
        "control_profiles": {
            "available": available_profiles,
            "automatic_selection": automatic_profile,
            "note": (
                "Only a signed-in Codex or Claude CLI can control OJW. "
                "This check detects executables only; API keys are advisory-only."
            ),
        },
        "provider_policy": {
            "controller": registry.controller,
            "trust_tiers": registry.data.get("trust_tiers"),
            "gateway_roles": [
                role
                for role in registry.roles
                if registry.role_policy(role).get("gateway_eligible") is True
            ],
        },
    }


def onboarding_report(
    root: Path,
    *,
    environment: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Show safe credential/setup guidance without invoking a provider."""

    env = os.environ if environment is None else environment
    registry = _registry(root, environment=env, include_dotenv=True)
    gateway = ProviderGateway(registry, runtime_root=runtime_root(root, env))
    report = onboarding_guidance(gateway)
    report["network_calls"] = False
    report["mode"] = mode_state(root, env)
    report["trust_boundary"] = (
        "A discovered key remains disabled and advisory-only; it cannot become a controller, "
        "worker, verifier, judge, or jury seat."
    )
    return report


def seat_report(
    root: Path,
    *,
    environment: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    env = os.environ if environment is None else environment
    registry = _registry(root, environment=env, include_dotenv=False)
    plan = ProviderSeatPlanner(
        registry,
        runtime_root(root, env) / "provider-capability-ledger.json",
    ).plan()
    plan["recommendation_only"] = True
    plan["network_calls"] = False
    plan["mode"] = mode_state(root, env)
    plan["trust_boundary"] = (
        "This is a local recommendation. It does not rewrite configuration, enable a provider, "
        "or change a control-plane seat."
    )
    return plan


def _task_id_from_output(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    decoder = json.JSONDecoder()
    task_id: str | None = None
    for index, character in enumerate(value):
        if character != "{":
            continue
        try:
            payload, _ = decoder.raw_decode(value[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict) and isinstance(payload.get("task_id"), str):
            task_id = payload["task_id"]
    return task_id


def _queue_comparison_task(
    root: Path,
    task_id: str,
    environment: Mapping[str, str] | None = None,
) -> None:
    path, stored, session = _active_comparison(root, environment)
    pending = session.get("pending_ojw_tasks")
    pending = pending if isinstance(pending, list) else []
    if task_id not in pending:
        pending.append(task_id)
    session["pending_ojw_tasks"] = pending
    stored["session"] = session
    _write_comparison(path, stored)


def _observe_comparison_task(
    root: Path,
    task_id: str | None,
    environment: Mapping[str, str] | None = None,
) -> dict[str, str] | None:
    if task_id is None or comparison_state(root, environment)["enabled"] is not True:
        return None
    try:
        _, _, session = _active_comparison(root, environment)
        if isinstance(session.get("ojw_record"), str):
            return {"status": "not_captured", "reason": "comparison_ojw_record_already_exists"}
        task_directory = runtime_root(root, environment) / "tasks" / _comparison_label(task_id, "task_id")
        if not (task_directory / "result.json").is_file() or not (task_directory / "manifest.json").is_file():
            _queue_comparison_task(root, task_id, environment)
            return {"status": "pending", "task_id": task_id}
        captured = capture_ojw_comparison(root, task_id=task_id, environment=environment)
        return {"status": "captured", **captured}
    except CommunityError as exc:
        return {"status": "not_captured", "reason": str(exc)}


def _replay_process_output(result: Any) -> str:
    stdout = getattr(result, "stdout", "")
    stderr = getattr(result, "stderr", "")
    if isinstance(stdout, str) and stdout:
        print(stdout, end="" if stdout.endswith("\n") else "\n")
    if isinstance(stderr, str) and stderr:
        print(stderr, file=sys.stderr, end="" if stderr.endswith("\n") else "\n")
    return stdout if isinstance(stdout, str) else ""


def dispatch(
    root: Path,
    *,
    cwd: Path,
    packet: str,
    operation: str,
    wait: int,
    profile: str,
    environment: Mapping[str, str] | None = None,
    runner: Any = subprocess.run,
    which: Any = shutil.which,
) -> int:
    """Run an explicit packet only while the community switch is enabled."""

    env = os.environ if environment is None else environment
    root = resolve_root(root)
    state = mode_state(root, env)
    if state["mode"] != "on":
        print(_json(refusal_payload("community_mode_off")))
        return 3
    if operation not in {"auto", "read", "propose-write"}:
        raise CommunityError("invalid_operation")
    if wait < 0 or wait > 3600:
        raise CommunityError("invalid_wait_seconds")
    if not packet.strip():
        raise CommunityError("empty_packet")
    selected = select_profile(root, profile, which=which)
    child_environment = dict(env)
    child_environment["OJW_RUNTIME_DIR"] = str(runtime_root(root, env))
    child_environment["OJW_WORKSPACE_ROOT"] = str(root)
    child_environment["OJW_ROUTING_PROFILE"] = selected
    command = [
        sys.executable,
        "-m",
        "scripts.ojw_controller",
        "dispatch",
        "--cwd",
        str(cwd.expanduser().resolve()),
        "--operation",
        operation,
        "--wait",
        str(wait),
        "--packet-stdin",
    ]
    result = runner(
        command,
        cwd=root,
        env=child_environment,
        input=packet,
        text=True,
        capture_output=True,
        shell=False,
        check=False,
    )
    output = _replay_process_output(result)
    capture = _observe_comparison_task(root, _task_id_from_output(output), env)
    if capture is not None:
        print(_json({"comparison_capture": capture}))
    return int(result.returncode)


def _packet_text(path: Path | None) -> str:
    if path is None:
        return sys.stdin.read()
    try:
        return path.expanduser().read_text(encoding="utf-8")
    except OSError as exc:
        raise CommunityError("packet_file_unreadable") from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT, help="community OJW checkout")
    commands = parser.add_subparsers(dest="command", required=True)

    mode_parser = commands.add_parser("mode", help="inspect or change the local OJW opt-in switch")
    mode_parser.add_argument("value", choices=("status", "on", "off"))
    doctor_parser = commands.add_parser(
        "doctor", help="inspect prerequisites without provider calls"
    )
    doctor_parser.add_argument("--human", action="store_true", help="print an easy-to-read summary")
    onboarding_parser = commands.add_parser(
        "onboarding", help="show non-invoking provider guidance"
    )
    onboarding_parser.add_argument(
        "--human", action="store_true", help="print an easy-to-read summary"
    )
    seats_parser = commands.add_parser(
        "seats", help="show a non-mutating provider-stack recommendation"
    )
    seats_parser.add_argument("--human", action="store_true", help="print an easy-to-read summary")
    attest_parser = commands.add_parser(
        "attest",
        help="locally confirm that one reviewed advisory account has no payment method",
    )
    attest_parser.add_argument("provider")
    attest_parser.add_argument("--confirm-no-payment-method", action="store_true")
    attest_parser.add_argument("--valid-days", type=int, default=30)
    compare_parser = commands.add_parser(
        "compare",
        help="turn local A/B evidence capture on or off, then record or report a matched pair",
    )
    compare_parser.add_argument(
        "action",
        choices=("status", "on", "off", "native", "ojw", "refresh", "report"),
    )
    compare_parser.add_argument("--case-id")
    compare_parser.add_argument("--rubric-id")
    compare_parser.add_argument("--input", type=Path, help="standard CLI evidence JSON for native capture")
    compare_parser.add_argument("--task-id", help="completed local OJW task for OJW capture")
    compare_parser.add_argument("--accuracy-score", type=float)
    compare_parser.add_argument("--cost-usd", type=float)
    dispatch_parser = commands.add_parser("dispatch", help="dispatch one explicit OJW packet")
    dispatch_parser.add_argument("--cwd", type=Path, required=True, help="target project for the packet")
    dispatch_parser.add_argument("--packet", type=Path, help="JSON task packet; stdin when omitted")
    dispatch_parser.add_argument(
        "--operation", choices=("auto", "read", "propose-write"), default="read"
    )
    dispatch_parser.add_argument("--wait", type=int, default=0)
    dispatch_parser.add_argument("--profile", choices=("auto", "codex", "claude"), default="auto")
    args = parser.parse_args(argv)

    try:
        root = resolve_root(args.root)
        if args.command == "mode":
            state = mode_state(root) if args.value == "status" else set_mode(root, args.value)
            print(_json({"schema_version": 1, **state, "runtime_root": str(runtime_root(root))}))
            return 0
        if args.command == "doctor":
            report = doctor_report(root)
            print(render_human_report("doctor", report) if args.human else _json(report))
            return 0
        if args.command == "onboarding":
            report = onboarding_report(root)
            print(render_human_report("onboarding", report) if args.human else _json(report))
            return 0
        if args.command == "seats":
            report = seat_report(root)
            print(render_human_report("seats", report) if args.human else _json(report))
            return 0
        if args.command == "attest":
            print(
                _json(
                    attest_provider(
                        root,
                        provider=args.provider,
                        confirmed_no_payment_method=args.confirm_no_payment_method,
                        valid_days=args.valid_days,
                    )
                )
            )
            return 0
        if args.command == "compare":
            if args.action == "status":
                print(_json(comparison_state(root)))
                return 0
            if args.action == "on":
                print(
                    _json(
                        set_comparison(
                            root,
                            "on",
                            case_id=args.case_id,
                            rubric_id=args.rubric_id,
                        )
                    )
                )
                return 0
            if args.action == "off":
                print(_json(set_comparison(root, "off")))
                return 0
            if args.action == "native":
                if args.input is None:
                    raise CommunityError("comparison_native_input_required")
                print(
                    _json(
                        capture_standard_comparison(
                            root,
                            source_path=args.input,
                            cost_usd=args.cost_usd,
                        )
                    )
                )
                return 0
            if args.action == "ojw":
                if args.task_id is None:
                    raise CommunityError("comparison_ojw_task_id_required")
                print(
                    _json(
                        capture_ojw_comparison(
                            root,
                            task_id=args.task_id,
                            accuracy_score=args.accuracy_score,
                            cost_usd=args.cost_usd,
                        )
                    )
                )
                return 0
            if args.action == "refresh":
                print(_json(refresh_comparison(root)))
                return 0
            if args.action == "report":
                print(_json(comparison_report(root)))
                return 0
        if args.command == "dispatch":
            return dispatch(
                root,
                cwd=args.cwd,
                packet=_packet_text(args.packet),
                operation=args.operation,
                wait=args.wait,
                profile=args.profile,
            )
    except CommunityError as exc:
        print(_json(refusal_payload(str(exc))))
        return 2
    raise AssertionError(f"unhandled command: {args.command}")


if __name__ == "__main__":
    raise SystemExit(main())
