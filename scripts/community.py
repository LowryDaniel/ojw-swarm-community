#!/usr/bin/env python3
"""Always-ready, checkout-local entry point for community OJW work.

OJW coordinates the signed-in Codex and Claude Code CLIs without modifying an
installed ~/.codex/ojw runtime. It dispatches explicit task packets through
the checkout-local runtime and preserves the v3 review boundaries.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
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
RUNTIME_ENVIRONMENT = "OJW_COMMUNITY_RUNTIME_DIR"
ATTESTATION_FILENAME = "provider-attestations.local.json"
REFUSAL_GUIDANCE: dict[str, tuple[str, str]] = {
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
        "OJW is ready to coordinate work through this checkout.",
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
            "Next: dispatch a task packet with `python3 -m scripts.community dispatch`.",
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
    plan["trust_boundary"] = (
        "This is a local recommendation. It does not rewrite configuration, enable a provider, "
        "or change a control-plane seat."
    )
    return plan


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
    """Run an explicit packet through the checkout-local OJW runtime."""

    env = os.environ if environment is None else environment
    root = resolve_root(root)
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
    _replay_process_output(result)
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
