from __future__ import annotations

import importlib.util
import json
from pathlib import Path

HOOK_PATH = Path(__file__).resolve().parents[1] / "scripts" / "hooks" / "check_handoff_exists.py"

spec = importlib.util.spec_from_file_location("check_handoff_exists", HOOK_PATH)
assert spec and spec.loader
hook = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hook)


def test_task_from_command_handles_python_invocation() -> None:
    assert hook.task_from_command("python3 scripts/state_manager.py advance task-034") == "task-034"


def test_task_from_payload_scans_nested_tool_input() -> None:
    payload = {
        "tool_input": {
            "command": "cd /tmp && python3 scripts/state_manager.py advance task-033",
        }
    }

    assert hook.task_from_payload(json.dumps(payload)) == "task-033"


def test_task_from_payload_ignores_unrelated_commands() -> None:
    payload = {"tool_input": {"command": "python3 scripts/state_manager.py status task-033"}}

    assert hook.task_from_payload(json.dumps(payload)) is None
