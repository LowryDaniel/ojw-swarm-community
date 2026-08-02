#!/usr/bin/env python3
"""Install protected OJW v3 runtime files and remove retired hook interception."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import shutil
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

SOURCE_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RUNTIME = Path.home() / ".codex" / "ojw" / "runtime"
DEFAULT_AGENTS_DIR = Path.home() / ".codex" / "agents"
LEGACY_NATIVE_AGENT_PROFILES = ("default.toml", "explorer.toml", "worker.toml")
LEGACY_NATIVE_AGENT_SHA256 = {
    "default.toml": "be3dbe8db1f53a66653e8653fe1bbb91ae0f417cb967e6695ace7a2f7f78f0f8",
    "explorer.toml": "1c237a1bcf91906c4911d15207b10d46d4008990024be5f6a51454de2b96c7af",
    "worker.toml": "9d7033c84209345ce9267c92ca2fe8ca18229e98336861b3347e927b6d47679a",
}
LEGACY_MANAGED_EVENTS = ("SessionStart", "UserPromptSubmit", "SubagentStart")
RUNTIME_FILES = (
    "scripts/appserver_worker.py",
    "scripts/claude_worker.py",
    "scripts/codex_worker.py",
    "scripts/copilot_worker.py",
    "scripts/coordination.py",
    "scripts/model_catalog.py",
    "scripts/orchestration.py",
    "scripts/project_isolation.py",
    "scripts/ojw_controller.py",
    "scripts/provider_gateway.py",
    "scripts/provider_state.py",
    "scripts/redaction.py",
    "scripts/routing_policy.py",
    "scripts/verify_appserver_boundary.py",
    "scripts/verify_controller_write_canary.py",
    "scripts/hooks/ojw_codex_hook.py",
    "config/model-routing-policy.json",
    "config/copilot-workers.json",
    "config/providers.json",
    "config/registered-verifiers.json",
    "config/schemas/route.schema.json",
    "config/schemas/task-packet.schema.json",
    "config/schemas/task-ledger.schema.json",
    "config/schemas/progress-event.schema.json",
    "config/schemas/judge-result.schema.json",
    "config/schemas/worker-result.schema.json",
    "config/schemas/verifier-result.schema.json",
)


def _command(runtime_dir: Path) -> str:
    return f"python3 {runtime_dir.resolve() / 'scripts' / 'hooks' / 'ojw_codex_hook.py'}"


@contextmanager
def _lock(path: Path) -> Iterator[None]:
    lock_path = path.with_suffix(path.suffix + ".lock")
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    with os.fdopen(fd, "r+") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _atomic_bytes(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temp = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp, 0o600)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _atomic_write(path: Path, payload: dict[str, Any]) -> None:
    _atomic_bytes(path, (json.dumps(payload, indent=2) + "\n").encode())


def _load(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"hooks": {}}
    if not isinstance(data, dict) or not isinstance(data.get("hooks"), dict):
        raise ValueError("invalid hooks.json structure")
    return data


def _is_ojw_hook(hook: Any, command: str) -> bool:
    if not isinstance(hook, dict):
        return False
    value = hook.get("command")
    return isinstance(value, str) and (
        value == command or value.rstrip().endswith("/scripts/hooks/ojw_codex_hook.py")
    )


def _remove_legacy_hooks(hooks: dict[str, Any], command: str) -> list[str]:
    removed: list[str] = []
    for event in LEGACY_MANAGED_EVENTS:
        groups = hooks.get(event)
        if not isinstance(groups, list):
            continue
        kept_groups: list[Any] = []
        event_removed = False
        for group in groups:
            if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
                kept_groups.append(group)
                continue
            kept_hooks = [hook for hook in group["hooks"] if not _is_ojw_hook(hook, command)]
            if len(kept_hooks) != len(group["hooks"]):
                event_removed = True
            if kept_hooks:
                kept_groups.append({**group, "hooks": kept_hooks})
        if kept_groups:
            hooks[event] = kept_groups
        else:
            hooks.pop(event, None)
        if event_removed:
            removed.append(event)
    return removed


def _managed_hook_events(hooks: dict[str, Any], command: str) -> list[str]:
    return [
        event
        for event in LEGACY_MANAGED_EVENTS
        if isinstance(hooks.get(event), list)
        and any(
            isinstance(group, dict)
            and any(_is_ojw_hook(hook, command) for hook in group.get("hooks", []))
            for group in hooks[event]
        )
    ]


def _install_runtime(runtime_dir: Path) -> dict[str, str]:
    runtime_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    if runtime_dir.is_symlink() or runtime_dir.stat().st_uid != os.getuid():
        raise ValueError("runtime directory must be owner-controlled and non-symlinked")
    os.chmod(runtime_dir, 0o700)
    hashes: dict[str, str] = {}
    for relative in RUNTIME_FILES:
        source = SOURCE_ROOT / relative
        content = source.read_bytes()
        destination = runtime_dir / relative
        _atomic_bytes(destination, content)
        hashes[relative] = hashlib.sha256(content).hexdigest()
    allowed = {Path(relative) for relative in RUNTIME_FILES}
    allowed.add(Path("runtime-manifest.json"))
    for path in sorted(runtime_dir.rglob("*"), key=lambda item: len(item.parts), reverse=True):
        relative = path.relative_to(runtime_dir)
        if path.is_symlink() or path.is_file():
            if relative not in allowed:
                path.unlink()
        elif path.is_dir():
            with suppress(OSError):
                path.rmdir()
    manifest = {"schema_version": 1, "owner_uid": os.getuid(), "files": hashes}
    _atomic_write(runtime_dir / "runtime-manifest.json", manifest)
    return hashes


def _managed_profile(path: Path, name: str) -> bool:
    return (
        path.is_file()
        and not path.is_symlink()
        and hashlib.sha256(path.read_bytes()).hexdigest() == LEGACY_NATIVE_AGENT_SHA256[name]
    )


def _remove_managed_native_agents(agents_dir: Path) -> list[str]:
    if not agents_dir.exists():
        return []
    if agents_dir.is_symlink() or agents_dir.stat().st_uid != os.getuid():
        raise ValueError("native agent directory must be owner-controlled and non-symlinked")
    managed: list[str] = []
    for name in LEGACY_NATIVE_AGENT_PROFILES:
        destination = agents_dir / name
        if destination.is_symlink():
            raise ValueError(f"native agent profile must not be a symlink: {destination}")
        if _managed_profile(destination, name):
            managed.append(name)
    for name in managed:
        (agents_dir / name).unlink()
    return managed


def _tree_digest(path: Path) -> str | None:
    if not path.exists():
        return None
    if path.is_symlink() or not path.is_dir():
        raise ValueError(f"snapshot target must be a real directory: {path}")
    digest = hashlib.sha256()
    for item in sorted(path.rglob("*")):
        relative = item.relative_to(path).as_posix()
        if item.is_symlink():
            raise ValueError(f"snapshot target contains a symlink: {item}")
        digest.update(relative.encode())
        digest.update(b"\0")
        digest.update(str(item.stat().st_mode & 0o777).encode())
        digest.update(b"\0")
        if item.is_file():
            digest.update(item.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def _managed_state(path: Path, runtime_dir: Path, agents_dir: Path) -> dict[str, Any]:
    profiles = {}
    for name in LEGACY_NATIVE_AGENT_PROFILES:
        profile = agents_dir / name
        if profile.is_symlink() or (profile.exists() and not profile.is_file()):
            raise ValueError(f"native agent profile has an unsafe type: {profile}")
        profiles[name] = (
            hashlib.sha256(profile.read_bytes()).hexdigest() if profile.is_file() else None
        )
    return {
        "hooks_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "runtime_sha256": _tree_digest(runtime_dir),
        "profiles": profiles,
    }


def _create_snapshot(
    backup_dir: Path,
    hooks_path: Path,
    hooks_data: dict[str, Any],
    runtime_dir: Path,
    agents_dir: Path,
) -> Path:
    backup_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    while True:
        snapshot = backup_dir / f"install-snapshot-{time.time_ns()}"
        try:
            snapshot.mkdir(mode=0o700)
        except FileExistsError:
            continue
        break
    _atomic_write(snapshot / "hooks.json", hooks_data)
    runtime_exists = runtime_dir.exists()
    if runtime_exists:
        _tree_digest(runtime_dir)
        shutil.copytree(runtime_dir, snapshot / "runtime")
    agents_exists = agents_dir.exists()
    if agents_exists and (agents_dir.is_symlink() or not agents_dir.is_dir()):
        raise ValueError("native agent directory must be a real directory")
    profiles: dict[str, bool] = {}
    profile_backup = snapshot / "profiles"
    for name in LEGACY_NATIVE_AGENT_PROFILES:
        source = agents_dir / name
        if source.is_symlink() or (source.exists() and not source.is_file()):
            raise ValueError(f"native agent profile has an unsafe type: {source}")
        profiles[name] = source.is_file()
        if source.is_file():
            _atomic_bytes(profile_backup / name, source.read_bytes())
    manifest = {
        "schema_version": 2,
        "hooks_path": str(hooks_path),
        "runtime_path": str(runtime_dir),
        "agents_path": str(agents_dir),
        "pre_state": {
            "runtime_exists": runtime_exists,
            "agents_exists": agents_exists,
            "profiles": profiles,
        },
    }
    manifest_path = snapshot / "manifest.json"
    _atomic_write(manifest_path, manifest)
    return manifest_path


def _restore_snapshot(
    hooks_path: Path,
    manifest_path: Path,
    runtime_dir: Path,
    agents_dir: Path,
    *,
    require_post_state: bool,
) -> None:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    snapshot = manifest_path.parent
    if (
        manifest.get("schema_version") != 2
        or manifest.get("hooks_path") != str(hooks_path)
        or manifest.get("runtime_path") != str(runtime_dir)
        or manifest.get("agents_path") != str(agents_dir)
    ):
        raise ValueError("snapshot does not match the requested install targets")
    if require_post_state and _managed_state(hooks_path, runtime_dir, agents_dir) != manifest.get(
        "post_state"
    ):
        raise RuntimeError("install targets changed after installation; rollback refused")
    hooks_data = _load(snapshot / "hooks.json")
    _atomic_write(hooks_path, hooks_data)
    if runtime_dir.is_symlink():
        raise ValueError("runtime directory must not be a symlink")
    if runtime_dir.exists():
        shutil.rmtree(runtime_dir)
    if manifest["pre_state"]["runtime_exists"]:
        shutil.copytree(snapshot / "runtime", runtime_dir)
    agents_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    for name, existed in manifest["pre_state"]["profiles"].items():
        destination = agents_dir / name
        if destination.is_symlink() or (destination.exists() and not destination.is_file()):
            raise ValueError(f"native agent profile has an unsafe type: {destination}")
        destination.unlink(missing_ok=True)
        if existed:
            _atomic_bytes(destination, (snapshot / "profiles" / name).read_bytes())
    if not manifest["pre_state"].get("agents_exists"):
        with suppress(OSError):
            agents_dir.rmdir()


def install(
    path: Path,
    backup_dir: Path,
    runtime_dir: Path = DEFAULT_RUNTIME,
    agents_dir: Path = DEFAULT_AGENTS_DIR,
) -> dict[str, Any]:
    with _lock(path):
        data = _load(path)
        backup = _create_snapshot(backup_dir, path, data, runtime_dir, agents_dir)
        try:
            hashes = _install_runtime(runtime_dir)
            native_agents_removed = _remove_managed_native_agents(agents_dir)
            command = _command(runtime_dir)
            hooks = data["hooks"]
            removed = _remove_legacy_hooks(hooks, command)
            _atomic_write(path, data)
            manifest = json.loads(backup.read_text(encoding="utf-8"))
            manifest["post_state"] = _managed_state(path, runtime_dir, agents_dir)
            _atomic_write(backup, manifest)
        except BaseException:
            _restore_snapshot(path, backup, runtime_dir, agents_dir, require_post_state=False)
            raise
    return {
        "status": "installed",
        "path": str(path),
        "backup": str(backup),
        "runtime": str(runtime_dir),
        "runtime_files": len(hashes),
        "removed_hooks": removed,
        "native_agents_removed": native_agents_removed,
    }


def _verify_runtime(runtime_dir: Path) -> dict[str, Any]:
    manifest_path = runtime_dir / "runtime-manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"valid": False, "reason": "missing_manifest"}
    if manifest.get("owner_uid") != os.getuid() or runtime_dir.stat().st_uid != os.getuid():
        return {"valid": False, "reason": "owner_mismatch"}
    if runtime_dir.stat().st_mode & 0o077:
        return {"valid": False, "reason": "runtime_permissions"}
    installed_hashes = manifest.get("files", {})
    if not isinstance(installed_hashes, dict) or set(installed_hashes) != set(RUNTIME_FILES):
        return {"valid": False, "reason": "source_manifest_mismatch"}
    source_hashes = {
        relative: hashlib.sha256((SOURCE_ROOT / relative).read_bytes()).hexdigest()
        for relative in RUNTIME_FILES
    }
    if installed_hashes != source_hashes:
        return {"valid": False, "reason": "source_runtime_drift"}
    expected_files = {Path(relative) for relative in installed_hashes}
    expected_files.add(Path("runtime-manifest.json"))
    for path in runtime_dir.rglob("*"):
        relative = path.relative_to(runtime_dir)
        if path.is_symlink():
            return {"valid": False, "reason": f"unexpected:{relative}"}
        if (
            path.is_file()
            and "__pycache__" not in relative.parts
            and relative not in expected_files
        ):
            return {"valid": False, "reason": f"unexpected:{relative}"}
    for relative, expected in installed_hashes.items():
        path = runtime_dir / relative
        try:
            content = path.read_bytes()
        except OSError:
            return {"valid": False, "reason": f"missing:{relative}"}
        if (
            hashlib.sha256(content).hexdigest() != expected
            or path.stat().st_uid != os.getuid()
            or path.stat().st_mode & 0o077
        ):
            return {"valid": False, "reason": f"invalid:{relative}"}
    return {"valid": True, "files": len(installed_hashes), "source_parity": True}


def _verify_native_agents(agents_dir: Path) -> dict[str, Any]:
    if not agents_dir.exists():
        return {"valid": True, "managed_profiles": []}
    if agents_dir.is_symlink() or agents_dir.stat().st_uid != os.getuid():
        return {"valid": False, "reason": "directory_owner_or_symlink"}
    managed = []
    for name in LEGACY_NATIVE_AGENT_PROFILES:
        installed = agents_dir / name
        if _managed_profile(installed, name):
            managed.append(name)
    return {"valid": not managed, "managed_profiles": managed}


def verify(
    path: Path,
    runtime_dir: Path = DEFAULT_RUNTIME,
    agents_dir: Path = DEFAULT_AGENTS_DIR,
) -> dict[str, Any]:
    data = _load(path)
    hooks = data["hooks"]
    command = _command(runtime_dir)
    managed_hooks = _managed_hook_events(hooks, command)
    preserved = {
        "recall_session_start": "recall-update.sh" in json.dumps(hooks.get("SessionStart", [])),
        "recall_stop": "recall-update.sh" in json.dumps(hooks.get("Stop", [])),
        "safety_pretool": "agentic-safety-gate.py" in json.dumps(hooks.get("PreToolUse", [])),
    }
    runtime = _verify_runtime(runtime_dir)
    native_agents = _verify_native_agents(agents_dir)
    valid = (
        not managed_hooks
        and all(preserved.values())
        and runtime.get("valid") is True
        and native_agents.get("valid") is True
    )
    return {
        "status": "verified" if valid else "failed",
        "managed_hooks": managed_hooks,
        "preserved": preserved,
        "runtime": runtime,
        "native_agents": native_agents,
    }


def rollback(
    path: Path,
    backup: Path,
    runtime_dir: Path = DEFAULT_RUNTIME,
    agents_dir: Path = DEFAULT_AGENTS_DIR,
) -> dict[str, Any]:
    with _lock(path):
        _restore_snapshot(
            path,
            backup,
            runtime_dir,
            agents_dir,
            require_post_state=True,
        )
    return {"status": "rolled_back", "path": str(path), "backup": str(backup)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("install", "verify", "rollback"))
    parser.add_argument("--hooks", type=Path, default=Path.home() / ".codex" / "hooks.json")
    parser.add_argument(
        "--backup-dir", type=Path, default=Path.home() / ".codex" / "ojw" / "backups"
    )
    parser.add_argument("--runtime", type=Path, default=DEFAULT_RUNTIME)
    parser.add_argument("--agents-dir", type=Path, default=DEFAULT_AGENTS_DIR)
    parser.add_argument("--backup", type=Path)
    args = parser.parse_args()
    if args.command == "install":
        result = install(
            args.hooks.resolve(),
            args.backup_dir.resolve(),
            args.runtime.resolve(),
            args.agents_dir.resolve(),
        )
    elif args.command == "verify":
        result = verify(args.hooks.resolve(), args.runtime.resolve(), args.agents_dir.resolve())
    else:
        if not args.backup:
            parser.error("rollback requires --backup")
        result = rollback(
            args.hooks.resolve(),
            args.backup.resolve(),
            args.runtime.resolve(),
            args.agents_dir.resolve(),
        )
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["status"] != "failed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
