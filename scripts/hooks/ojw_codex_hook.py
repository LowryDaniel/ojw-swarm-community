#!/usr/bin/env python3
"""Codex lifecycle hook adapter for OJW v2."""

from __future__ import annotations

import json
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

try:
    from ojw_controller import main  # noqa: E402, I001
except Exception:
    print(json.dumps({"continue": True, "systemMessage": "OJW hook unavailable; parent chat continues."}))
    raise SystemExit(0) from None


if __name__ == "__main__":
    sys.argv = [sys.argv[0], "hook"]
    raise SystemExit(main())
