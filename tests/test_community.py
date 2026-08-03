from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import community

ROOT = Path(__file__).resolve().parents[1]


def _environment(tmp_path: Path) -> dict[str, str]:
    return {community.RUNTIME_ENVIRONMENT: str(tmp_path / "runtime")}


def test_mode_is_off_by_default_and_persists_only_in_local_runtime(tmp_path: Path) -> None:
    environment = _environment(tmp_path)

    assert community.mode_state(ROOT, environment) == {"mode": "off", "source": "safe_default"}
    assert community.set_mode(ROOT, "on", environment) == {"mode": "on", "source": "local_state"}
    assert community.mode_state(ROOT, environment) == {"mode": "on", "source": "local_state"}
    assert (tmp_path / "runtime" / "community-mode.json").is_file()
    assert community.runtime_root(ROOT, environment) != Path.home() / ".codex" / "ojw"


def test_community_runtime_refuses_installed_codex_path() -> None:
    with pytest.raises(community.CommunityError, match="installed_codex_runtime"):
        community.runtime_root(
            ROOT,
            {community.RUNTIME_ENVIRONMENT: str(Path.home() / ".codex" / "ojw")},
        )


def test_environment_mode_override_does_not_mutate_saved_state(tmp_path: Path) -> None:
    environment = _environment(tmp_path)
    community.set_mode(ROOT, "on", environment)
    override = {**environment, community.MODE_ENVIRONMENT: "off"}

    assert community.mode_state(ROOT, override) == {"mode": "off", "source": "environment"}
    assert community.mode_state(ROOT, environment) == {"mode": "on", "source": "local_state"}


def test_comparison_is_off_by_default_and_has_an_isolated_labeled_session(tmp_path: Path) -> None:
    environment = _environment(tmp_path)

    assert community.comparison_state(ROOT, environment) == {
        "enabled": False,
        "source": "safe_default",
        "session": None,
    }
    enabled = community.set_comparison(
        ROOT,
        "on",
        case_id="routing-proof",
        rubric_id="routing-rubric-v1",
        environment=environment,
    )

    assert enabled["enabled"] is True
    assert enabled["session"]["case_id"] == "routing-proof"
    assert enabled["session"]["rubric_id"] == "routing-rubric-v1"
    assert (tmp_path / "runtime" / "community-comparison.json").is_file()
    disabled = community.set_comparison(ROOT, "off", environment=environment)
    assert disabled["enabled"] is False
    assert disabled["session"]["case_id"] == "routing-proof"


def test_active_comparison_captures_a_labeled_standard_baseline(tmp_path: Path) -> None:
    environment = _environment(tmp_path)
    source = tmp_path / "native.json"
    source.write_text(
        json.dumps(
            {
                "status": "completed",
                "wall_seconds": 4.5,
                "usage": {"input_tokens": 12, "output_tokens": 8},
                "scores": {"total": 91},
            }
        ),
        encoding="utf-8",
    )
    community.set_comparison(
        ROOT,
        "on",
        case_id="routing-proof",
        rubric_id="routing-rubric-v1",
        environment=environment,
    )

    captured = community.capture_standard_comparison(
        ROOT,
        source_path=source,
        environment=environment,
    )

    record_path = Path(captured["record"])
    record = json.loads(record_path.read_text(encoding="utf-8"))
    assert record["mode"] == "standard"
    assert record["case_id"] == "routing-proof"
    assert record["metrics"]["accuracy_score"] == 91
    assert community.comparison_state(ROOT, environment)["session"]["standard_record"] == str(record_path)


def test_comparison_records_ojw_then_reports_after_capture_is_off(tmp_path: Path) -> None:
    environment = _environment(tmp_path)
    source = tmp_path / "native.json"
    source.write_text(
        json.dumps(
            {
                "status": "completed",
                "wall_seconds": 4.5,
                "usage": {"input_tokens": 12, "output_tokens": 8},
                "scores": {"total": 91},
            }
        ),
        encoding="utf-8",
    )
    community.set_comparison(
        ROOT,
        "on",
        case_id="routing-proof",
        rubric_id="routing-rubric-v1",
        environment=environment,
    )
    community.capture_standard_comparison(ROOT, source_path=source, environment=environment)
    task_dir = tmp_path / "runtime" / "tasks" / "ojw-proof"
    task_dir.mkdir(parents=True)
    (task_dir / "result.json").write_text(
        json.dumps(
            {
                "status": "completed",
                "usage": {"input_tokens": 14, "output_tokens": 10, "total_tokens": 24},
                "judgment": {"verdict": "pass"},
                "model_invocations": [],
            }
        ),
        encoding="utf-8",
    )
    (task_dir / "manifest.json").write_text(
        json.dumps(
            {
                "task_id": "ojw-proof",
                "created_at": "2026-08-02T12:00:00+00:00",
                "updated_at": "2026-08-02T12:00:06+00:00",
            }
        ),
        encoding="utf-8",
    )

    captured = community.capture_ojw_comparison(
        ROOT,
        task_id="ojw-proof",
        accuracy_score=95,
        environment=environment,
    )
    community.set_comparison(ROOT, "off", environment=environment)
    report = community.comparison_report(ROOT, environment=environment)

    assert Path(captured["record"]).is_file()
    assert Path(report["comparison"]).is_file()
    assert "| accuracy_score | 91.0 | 95.0 | 4.0 |" in Path(report["markdown"]).read_text(
        encoding="utf-8"
    )


def test_auto_profile_chooses_only_an_available_control_cli() -> None:
    assert community.select_profile(ROOT, "auto", which=lambda command: command == "codex") == "codex"
    assert community.select_profile(ROOT, "auto", which=lambda command: command == "claude") == "claude"
    with pytest.raises(community.CommunityError, match="control_cli"):
        community.select_profile(ROOT, "auto", which=lambda command: None)


def test_dispatch_refuses_while_mode_is_off(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    environment = _environment(tmp_path)

    result = community.dispatch(
        ROOT,
        cwd=ROOT,
        packet='{"goal":"read one file"}',
        operation="read",
        wait=0,
        profile="auto",
        environment=environment,
        runner=lambda **kwargs: pytest.fail("runner must not be called"),
    )

    assert result == 3
    assert "community_mode_off" in capsys.readouterr().out


def test_dispatch_uses_isolated_runtime_when_enabled(tmp_path: Path) -> None:
    environment = _environment(tmp_path)
    community.set_mode(ROOT, "on", environment)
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


def test_enabled_comparison_captures_a_completed_wrapper_task(tmp_path: Path) -> None:
    environment = _environment(tmp_path)
    community.set_mode(ROOT, "on", environment)
    community.set_comparison(
        ROOT,
        "on",
        case_id="routing-proof",
        rubric_id="routing-rubric-v1",
        environment=environment,
    )
    task_dir = tmp_path / "runtime" / "tasks" / "ojw-captured"
    task_dir.mkdir(parents=True)
    (task_dir / "result.json").write_text(
        json.dumps(
            {
                "status": "completed",
                "usage": {"input_tokens": 8, "output_tokens": 4, "total_tokens": 12},
                "model_invocations": [],
            }
        ),
        encoding="utf-8",
    )
    (task_dir / "manifest.json").write_text(
        json.dumps(
            {
                "task_id": "ojw-captured",
                "created_at": "2026-08-02T12:00:00+00:00",
                "updated_at": "2026-08-02T12:00:04+00:00",
            }
        ),
        encoding="utf-8",
    )

    result = community.dispatch(
        ROOT,
        cwd=ROOT,
        packet='{"goal":"read one file"}',
        operation="read",
        wait=1,
        profile="auto",
        environment=environment,
        runner=lambda *args, **kwargs: SimpleNamespace(
            returncode=0,
            stdout=json.dumps({"status": "completed", "task_id": "ojw-captured"}),
            stderr="",
        ),
        which=lambda command: "/mock/bin/codex" if command == "codex" else None,
    )

    assert result == 0
    record_path = Path(community.comparison_state(ROOT, environment)["session"]["ojw_record"])
    assert record_path.is_file()
    assert json.loads(record_path.read_text(encoding="utf-8"))["source"]["task_id"] == "ojw-captured"


def test_comparison_refresh_collects_a_wrapper_task_that_finished_later(tmp_path: Path) -> None:
    environment = _environment(tmp_path)
    community.set_mode(ROOT, "on", environment)
    community.set_comparison(
        ROOT,
        "on",
        case_id="routing-proof",
        rubric_id="routing-rubric-v1",
        environment=environment,
    )

    result = community.dispatch(
        ROOT,
        cwd=ROOT,
        packet='{"goal":"read one file"}',
        operation="read",
        wait=0,
        profile="auto",
        environment=environment,
        runner=lambda *args, **kwargs: SimpleNamespace(
            returncode=0,
            stdout=json.dumps({"status": "dispatched", "task_id": "ojw-later"}),
            stderr="",
        ),
        which=lambda command: "/mock/bin/codex" if command == "codex" else None,
    )

    assert result == 0
    assert community.comparison_state(ROOT, environment)["session"]["pending_ojw_tasks"] == ["ojw-later"]
    task_dir = tmp_path / "runtime" / "tasks" / "ojw-later"
    task_dir.mkdir(parents=True)
    (task_dir / "result.json").write_text(
        json.dumps({"status": "completed", "usage": {}, "model_invocations": []}),
        encoding="utf-8",
    )
    (task_dir / "manifest.json").write_text(
        json.dumps({"task_id": "ojw-later"}),
        encoding="utf-8",
    )

    refreshed = community.refresh_comparison(ROOT, environment=environment)

    assert refreshed["captured_task_ids"] == ["ojw-later"]
    assert refreshed["pending_task_ids"] == []
    assert community.comparison_state(ROOT, environment)["session"]["ojw_record"] is not None


def test_cli_exposes_the_independent_comparison_toggle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv(community.RUNTIME_ENVIRONMENT, str(tmp_path / "runtime"))

    assert (
        community.main(
            [
                "--root",
                str(ROOT),
                "compare",
                "on",
                "--case-id",
                "routing-proof",
                "--rubric-id",
                "routing-rubric-v1",
            ]
        )
        == 0
    )
    enabled = json.loads(capsys.readouterr().out)
    assert enabled["enabled"] is True
    assert community.main(["--root", str(ROOT), "compare", "status"]) == 0
    assert json.loads(capsys.readouterr().out)["session"]["case_id"] == "routing-proof"


def test_doctor_never_reports_or_uses_a_supplied_api_key(tmp_path: Path) -> None:
    report = community.doctor_report(
        ROOT,
        environment={**_environment(tmp_path), "GROQ_API_KEY": "not-for-output"},
        which=lambda command: None,
    )

    assert report["network_calls"] is False
    assert report["control_profiles"]["automatic_selection"] is None
    assert "not-for-output" not in str(report)


def test_human_doctor_output_explains_the_safe_default_and_next_step(tmp_path: Path) -> None:
    report = community.doctor_report(
        ROOT,
        environment=_environment(tmp_path),
        which=lambda command: None,
    )

    rendered = community.render_human_report("doctor", report)

    assert "OJW community readiness" in rendered
    assert "Safe default: OJW is OFF" in rendered
    assert "No Codex or Claude CLI was found" in rendered
    assert "Install and sign in to one CLI" in rendered


def test_refusal_payload_explains_how_to_enable_ojw() -> None:
    refusal = community.refusal_payload("community_mode_off")

    assert refusal["reason"] == "community_mode_off"
    assert "off" in refusal["message"].lower()
    assert refusal["next"] == "Run python3 -m scripts.community mode on to opt in."


def test_cli_exposes_human_doctor_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv(community.RUNTIME_ENVIRONMENT, str(tmp_path / "runtime"))

    assert community.main(["--root", str(ROOT), "doctor", "--human"]) == 0

    output = capsys.readouterr().out
    assert "OJW community readiness" in output
    assert "Safe default: OJW is OFF" in output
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
    assert report["mode"] == {"mode": "off", "source": "safe_default"}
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

    saved = json.loads((config / "provider-attestations.local.json").read_text(encoding="utf-8"))
    assert result["provider"] == "groq"
    assert saved["providers"]["groq"]["basis"] == "user_attested_no_payment_method"
