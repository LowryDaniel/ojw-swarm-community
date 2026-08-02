#!/usr/bin/env python3
"""PreToolUse hook for OJW Swarm stage gating.

When a Bash command attempts `state_manager.py advance <task_id>`, run the
same handoff gate as `state_manager.py check-advance`. The state manager also
enforces the gate directly; this hook catches the problem before the command
executes and gives a clearer message in Claude/Codex tool surfaces.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
STATE_MANAGER = ROOT / "scripts" / "state_manager.py"


def iter_strings(value) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from iter_strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from iter_strings(item)


def task_from_command(command: str) -> str | None:
    try:
        tokens = shlex.split(command)
    except ValueError:
        tokens = command.split()
    for idx, token in enumerate(tokens):
        if Path(token).name != "state_manager.py":
            continue
        if idx + 2 < len(tokens) and tokens[idx + 1] == "advance":
            return tokens[idx + 2]
    match = re.search(r"state_manager\.py\s+advance\s+([A-Za-z0-9_-]+)", command)
    return match.group(1) if match else None


def task_from_payload(raw: str) -> str | None:
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return task_from_command(raw)
    for text in iter_strings(payload):
        task_id = task_from_command(text)
        if task_id:
            return task_id
    return None


def main() -> int:
    raw = sys.stdin.read()
    task_id = task_from_payload(raw)
    if not task_id:
        return 0

    env = os.environ.copy()
    env.setdefault("OJW_STAGE_GATE", "deny")
    result = subprocess.run(
        [sys.executable, str(STATE_MANAGER), "check-advance", task_id],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        print(detail or f"OJW stage gate blocked advance for {task_id}", file=sys.stderr)
    return result.returncode


if __name__ == "__main__":
    sys.exit(main())
