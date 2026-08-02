from __future__ import annotations

import ast
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

from scripts import install_codex_hooks


def _existing_hooks() -> dict:
    return {
        "hooks": {
            "PreToolUse": [
                {
                    "matcher": "Bash",
                    "hooks": [{"type": "command", "command": "python3 agentic-safety-gate.py"}],
                }
            ],
            "SessionStart": [
                {
                    "matcher": "",
                    "hooks": [{"type": "command", "command": "recall-update.sh >/dev/null 2>&1 &"}],
                }
            ],
            "Stop": [
                {"hooks": [{"type": "command", "command": "recall-update.sh >/dev/null 2>&1 &"}]}
            ],
        }
    }


def _write_retired_profiles(monkeypatch, agents_dir: Path) -> dict[str, bytes]:
    contents = {
        "default.toml": b"retired-default\n",
        "explorer.toml": b"retired-explorer\n",
        "worker.toml": b"retired-worker\n",
    }
    monkeypatch.setattr(
        install_codex_hooks,
        "LEGACY_NATIVE_AGENT_SHA256",
        {name: hashlib.sha256(content).hexdigest() for name, content in contents.items()},
    )
    agents_dir.mkdir()
    for name, content in contents.items():
        (agents_dir / name).write_bytes(content)
    return contents


def _runtime_local_dependencies() -> set[str]:
    scripts_dir = install_codex_hooks.SOURCE_ROOT / "scripts"
    local_modules = {path.stem for path in scripts_dir.glob("*.py")}
    dependencies: set[str] = set()
    for relative in install_codex_hooks.RUNTIME_FILES:
        source = install_codex_hooks.SOURCE_ROOT / relative
        if source.suffix != ".py":
            continue
        tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                module = node.module.lstrip(".").split(".")[0]
                if module in local_modules:
                    dependencies.add(module)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    module = alias.name.split(".")[0]
                    if module in local_modules:
                        dependencies.add(module)
    return dependencies


def test_runtime_manifest_contains_local_dependency_closure() -> None:
    installed_modules = {
        Path(relative).stem
        for relative in install_codex_hooks.RUNTIME_FILES
        if relative.endswith(".py")
    }

    assert _runtime_local_dependencies() <= installed_modules


def test_install_merges_preserves_and_is_idempotent(tmp_path, monkeypatch) -> None:
    hooks = tmp_path / "hooks.json"
    backups = tmp_path / "backups"
    runtime = tmp_path / "runtime"
    agents_dir = tmp_path / "agents"
    command = install_codex_hooks._command(runtime)
    existing = _existing_hooks()
    existing["hooks"]["SessionStart"].append(
        {"hooks": [{"type": "command", "command": command}]}
    )
    existing["hooks"]["UserPromptSubmit"] = [
        {
            "hooks": [
                {"type": "command", "command": command},
                {
                    "type": "command",
                    "command": "python3 /old/ojw/runtime/scripts/hooks/ojw_codex_hook.py",
                },
            ]
        }
    ]
    existing["hooks"]["SubagentStart"] = [
        {"hooks": [{"type": "command", "command": command}]}
    ]
    hooks.write_text(json.dumps(existing), encoding="utf-8")
    _write_retired_profiles(monkeypatch, agents_dir)
    (agents_dir / "custom.toml").write_text("name = 'custom'\n", encoding="utf-8")

    first = install_codex_hooks.install(hooks, backups, runtime, agents_dir)
    second = install_codex_hooks.install(hooks, backups, runtime, agents_dir)
    verification = install_codex_hooks.verify(hooks, runtime, agents_dir)
    data = json.loads(hooks.read_text())

    assert first["removed_hooks"] == ["SessionStart", "UserPromptSubmit", "SubagentStart"]
    assert second["removed_hooks"] == []
    assert verification["status"] == "verified"
    assert "UserPromptSubmit" not in data["hooks"]
    assert "SubagentStart" not in data["hooks"]
    assert "recall-update.sh" in json.dumps(data["hooks"]["SessionStart"])
    assert "agentic-safety-gate.py" in json.dumps(data["hooks"]["PreToolUse"])
    assert "ojw_codex_hook.py" not in json.dumps(data)
    assert first["native_agents_removed"] == [
        "default.toml",
        "explorer.toml",
        "worker.toml",
    ]
    assert sorted(path.name for path in agents_dir.glob("*.toml")) == ["custom.toml"]
    assert verification["native_agents"]["valid"] is True
    assert first["backup"] != second["backup"]
    snapshot = Path(first["backup"]).parent
    assert json.loads((snapshot / "hooks.json").read_text(encoding="utf-8")) == existing
    assert sorted(path.name for path in (snapshot / "profiles").glob("*.toml")) == [
        "default.toml",
        "explorer.toml",
        "worker.toml",
    ]


def test_verify_rejects_runtime_tampering(tmp_path) -> None:
    hooks = tmp_path / "hooks.json"
    hooks.write_text(json.dumps(_existing_hooks()), encoding="utf-8")
    runtime = tmp_path / "runtime"
    agents_dir = tmp_path / "agents"
    install_codex_hooks.install(hooks, tmp_path / "backups", runtime, agents_dir)
    target = runtime / "scripts" / "ojw_controller.py"
    target.write_text(target.read_text(encoding="utf-8") + "\n# tampered\n", encoding="utf-8")

    assert install_codex_hooks.verify(hooks, runtime, agents_dir)["status"] == "failed"


def test_install_prunes_files_outside_the_runtime_manifest(tmp_path) -> None:
    hooks = tmp_path / "hooks.json"
    hooks.write_text(json.dumps(_existing_hooks()), encoding="utf-8")
    runtime = tmp_path / "runtime"
    agents_dir = tmp_path / "agents"
    install_codex_hooks.install(hooks, tmp_path / "backups", runtime, agents_dir)
    stale_source = runtime / "scripts" / "retired_adapter.py"
    stale_cache = runtime / "scripts" / "__pycache__" / "retired_adapter.pyc"
    stale_source.write_text("obsolete = True\n", encoding="utf-8")
    stale_cache.parent.mkdir()
    stale_cache.write_bytes(b"obsolete")

    install_codex_hooks.install(hooks, tmp_path / "backups", runtime, agents_dir)

    assert not stale_source.exists()
    assert not stale_cache.exists()
    assert install_codex_hooks.verify(hooks, runtime, agents_dir)["status"] == "verified"


def test_installed_runtime_controller_is_directly_executable(tmp_path) -> None:
    hooks = tmp_path / "hooks.json"
    hooks.write_text(json.dumps(_existing_hooks()), encoding="utf-8")
    runtime = tmp_path / "runtime"
    install_codex_hooks.install(hooks, tmp_path / "backups", runtime, tmp_path / "agents")

    result = subprocess.run(
        [sys.executable, str(runtime / "scripts" / "ojw_controller.py"), "dispatch", "--help"],
        capture_output=True,
        check=False,
        text=True,
        timeout=10,
    )

    assert result.returncode == 0, result.stderr
    assert "usage:" in result.stdout


def test_verify_rejects_unexpected_runtime_source(tmp_path) -> None:
    hooks = tmp_path / "hooks.json"
    hooks.write_text(json.dumps(_existing_hooks()), encoding="utf-8")
    runtime = tmp_path / "runtime"
    agents_dir = tmp_path / "agents"
    install_codex_hooks.install(hooks, tmp_path / "backups", runtime, agents_dir)
    unexpected = runtime / "scripts" / "unexpected.py"
    unexpected.write_text("unexpected = True\n", encoding="utf-8")

    result = install_codex_hooks.verify(hooks, runtime, agents_dir)

    assert result["status"] == "failed"
    assert result["runtime"]["reason"] == "unexpected:scripts/unexpected.py"


def test_verify_rejects_reintroduced_ojw_managed_native_profile(tmp_path, monkeypatch) -> None:
    hooks = tmp_path / "hooks.json"
    hooks.write_text(json.dumps(_existing_hooks()), encoding="utf-8")
    runtime = tmp_path / "runtime"
    agents_dir = tmp_path / "agents"
    install_codex_hooks.install(hooks, tmp_path / "backups", runtime, agents_dir)
    contents = _write_retired_profiles(monkeypatch, agents_dir)
    for name in ("explorer.toml", "worker.toml"):
        (agents_dir / name).unlink()
    assert (agents_dir / "default.toml").read_bytes() == contents["default.toml"]

    result = install_codex_hooks.verify(hooks, runtime, agents_dir)

    assert result["status"] == "failed"
    assert result["native_agents"]["managed_profiles"] == ["default.toml"]


def test_user_native_agent_profiles_are_preserved_and_unmanaged(tmp_path) -> None:
    hooks = tmp_path / "hooks.json"
    hooks.write_text(json.dumps(_existing_hooks()), encoding="utf-8")
    agents_dir = tmp_path / "agents"
    agents_dir.mkdir()
    (agents_dir / "default.toml").write_text("name = 'user-default'\n", encoding="utf-8")

    result = install_codex_hooks.install(
        hooks, tmp_path / "backups", tmp_path / "runtime", agents_dir
    )

    assert result["native_agents_removed"] == []
    assert (agents_dir / "default.toml").read_text(encoding="utf-8") == "name = 'user-default'\n"
    assert install_codex_hooks.verify(
        hooks, tmp_path / "runtime", agents_dir
    )["status"] == "verified"


def test_rollback_restores_exact_prior_definition(tmp_path) -> None:
    hooks = tmp_path / "hooks.json"
    original = _existing_hooks()
    hooks.write_text(json.dumps(original), encoding="utf-8")
    runtime = tmp_path / "runtime"
    agents = tmp_path / "agents"
    result = install_codex_hooks.install(hooks, tmp_path / "backups", runtime, agents)

    install_codex_hooks.rollback(hooks, Path(result["backup"]), runtime, agents)

    assert json.loads(hooks.read_text()) == original
    assert not runtime.exists()
    assert not agents.exists()


def test_rollback_restores_runtime_and_retired_profiles(tmp_path, monkeypatch) -> None:
    hooks = tmp_path / "hooks.json"
    original_hooks = _existing_hooks()
    hooks.write_text(json.dumps(original_hooks), encoding="utf-8")
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    (runtime / "old-runtime.txt").write_text("old runtime\n", encoding="utf-8")
    agents = tmp_path / "agents"
    retired = _write_retired_profiles(monkeypatch, agents)

    result = install_codex_hooks.install(hooks, tmp_path / "backups", runtime, agents)
    assert not any((agents / name).exists() for name in retired)

    install_codex_hooks.rollback(hooks, Path(result["backup"]), runtime, agents)

    assert json.loads(hooks.read_text()) == original_hooks
    assert sorted(path.name for path in runtime.iterdir()) == ["old-runtime.txt"]
    assert {name: (agents / name).read_bytes() for name in retired} == retired


def test_verify_rejects_self_consistent_but_stale_runtime(tmp_path, monkeypatch) -> None:
    source = tmp_path / "source"
    for relative in install_codex_hooks.RUNTIME_FILES:
        destination = source / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(install_codex_hooks.SOURCE_ROOT / relative, destination)
    monkeypatch.setattr(install_codex_hooks, "SOURCE_ROOT", source)
    hooks = tmp_path / "hooks.json"
    hooks.write_text(json.dumps(_existing_hooks()), encoding="utf-8")
    runtime = tmp_path / "runtime"
    agents = tmp_path / "agents"
    install_codex_hooks.install(hooks, tmp_path / "backups", runtime, agents)
    controller = source / "scripts" / "ojw_controller.py"
    controller.write_text(controller.read_text(encoding="utf-8") + "\n# newer source\n")

    result = install_codex_hooks.verify(hooks, runtime, agents)

    assert result["status"] == "failed"
    assert result["runtime"]["reason"] == "source_runtime_drift"


def test_rollback_refuses_post_install_drift(tmp_path) -> None:
    hooks = tmp_path / "hooks.json"
    hooks.write_text(json.dumps(_existing_hooks()), encoding="utf-8")
    runtime = tmp_path / "runtime"
    agents = tmp_path / "agents"
    result = install_codex_hooks.install(hooks, tmp_path / "backups", runtime, agents)
    hooks.write_text(json.dumps({"hooks": {"custom": []}}), encoding="utf-8")

    try:
        install_codex_hooks.rollback(hooks, Path(result["backup"]), runtime, agents)
    except RuntimeError as exc:
        assert "changed after installation" in str(exc)
    else:
        raise AssertionError("rollback accepted drifted install targets")
