from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import community

ROOT = Path(__file__).resolve().parents[1]


def _environment(tmp_path: Path) -> dict[str, str]:
    return {community.RUNTIME_ENVIRONMENT: str(tmp_path / "runtime")}


def test_community_runtime_refuses_installed_codex_path() -> None:
    with pytest.raises(community.CommunityError, match="installed_codex_runtime"):
        community.runtime_root(
            ROOT,
            {community.RUNTIME_ENVIRONMENT: str(Path.home() / ".codex" / "ojw")},
        )


def test_auto_profile_chooses_only_an_available_control_cli() -> None:
    assert community.select_profile(ROOT, "auto", which=lambda command: command == "codex") == "codex"
    assert community.select_profile(ROOT, "auto", which=lambda command: command == "claude") == "claude"
    with pytest.raises(community.CommunityError, match="control_cli"):
        community.select_profile(ROOT, "auto", which=lambda command: None)


def test_dispatch_runs_without_a_local_opt_in_switch(tmp_path: Path) -> None:
    environment = _environment(tmp_path)
    observed: dict[str, object] = {}

    def runner(command, **kwargs):
        observed["command"] = command
        observed.update(kwargs)
        return SimpleNamespace(returncode=0)

    result = community.dispatch(
        ROOT,
        cwd=ROOT,
        packet='{"goal":"read one file"}',
        operation="read",
        wait=0,
        profile="auto",
        environment=environment,
        runner=runner,
        which=lambda command: "/mock/bin/codex" if command == "codex" else None,
    )

    assert result == 0
    child_environment = observed["env"]
    assert isinstance(child_environment, dict)
    assert child_environment["OJW_RUNTIME_DIR"] == str(tmp_path / "runtime")
    assert child_environment["OJW_RUNTIME_DIR"] != str(Path.home() / ".codex" / "ojw")
    assert child_environment["OJW_ROUTING_PROFILE"] == "codex"
    command = observed["command"]
    assert isinstance(command, list)
    assert command[-1] == "--packet-stdin"


def test_cli_does_not_expose_legacy_mode_or_comparison_commands() -> None:
    with pytest.raises(SystemExit) as mode_exit:
        community.main(["--root", str(ROOT), "mode", "status"])
    with pytest.raises(SystemExit) as comparison_exit:
        community.main(["--root", str(ROOT), "compare", "status"])

    assert mode_exit.value.code == 2
    assert comparison_exit.value.code == 2


def test_doctor_never_reports_or_uses_a_supplied_api_key(tmp_path: Path) -> None:
    report = community.doctor_report(
        ROOT,
        environment={**_environment(tmp_path), "GROQ_API_KEY": "not-for-output"},
        which=lambda command: None,
    )

    assert report["network_calls"] is False
    assert report["control_profiles"]["automatic_selection"] is None
    assert "not-for-output" not in str(report)


def test_human_doctor_output_describes_an_always_ready_ojw_checkout(tmp_path: Path) -> None:
    report = community.doctor_report(
        ROOT,
        environment=_environment(tmp_path),
        which=lambda command: None,
    )

    rendered = community.render_human_report("doctor", report)

    assert "OJW community readiness" in rendered
    assert "OJW is ready to coordinate work" in rendered
    assert "No Codex or Claude CLI was found" in rendered
    assert "Install and sign in to one CLI" in rendered


def test_cli_exposes_human_doctor_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv(community.RUNTIME_ENVIRONMENT, str(tmp_path / "runtime"))

    assert community.main(["--root", str(ROOT), "doctor", "--human"]) == 0

    output = capsys.readouterr().out
    assert "OJW community readiness" in output
    assert "OJW is ready to coordinate work" in output
    assert '"schema_version"' not in output


def test_human_onboarding_lists_reviewed_provider_signup_links() -> None:
    rendered = community.render_human_report(
        "onboarding",
        {
            "credential_detected_provider_ids": [],
            "ready_provider_ids": [],
            "providers": [{"id": "groq", "signup_url": "https://console.groq.com/authenticate"}],
        },
    )

    assert "Reviewed provider sign-up pages" in rendered
    assert "groq: https://console.groq.com/authenticate" in rendered


def test_onboarding_is_noninvoking_and_uses_the_release_local_runtime(tmp_path: Path) -> None:
    report = community.onboarding_report(ROOT, environment=_environment(tmp_path))

    assert report["network_calls"] is False
    assert "mode" not in report
    assert "controller" in report["trust_boundary"]


def test_local_attestation_requires_an_explicit_no_payment_method_confirmation(tmp_path: Path) -> None:
    checkout = tmp_path / "checkout"
    config = checkout / "config"
    config.mkdir(parents=True)
    for name in ("providers.json", "known-providers.json"):
        (config / name).write_text((ROOT / "config" / name).read_text(encoding="utf-8"), encoding="utf-8")

    with pytest.raises(community.CommunityError, match="confirmation"):
        community.attest_provider(
            checkout,
            provider="groq",
            confirmed_no_payment_method=False,
            valid_days=14,
        )

    result = community.attest_provider(
        checkout,
        provider="groq",
        confirmed_no_payment_method=True,
        valid_days=14,
    )

    assert result["provider"] == "groq"
    assert (config / "provider-attestations.local.json").is_file()
