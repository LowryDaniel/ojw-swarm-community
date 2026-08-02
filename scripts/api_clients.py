"""Retired direct-provider compatibility shim.

OJW used to expose a direct OpenAI REST client here.  It bypassed the provider
registry, hard-free billing guard, trust-tier roles, quota ledger, and redaction
boundary.  Keep the module and command name only long enough to give callers a
clear migration error; this file deliberately cannot make a network request.
"""

from __future__ import annotations

import argparse
import sys

MIGRATION_MESSAGE = (
    "Direct provider calls are retired. Configure a reviewed provider in "
    "config/providers.json and use scripts/provider_gateway.py instead. "
    "Discovery alone is disabled and non-invoking."
)


def call_openai(system_prompt: str, user_prompt: str, model: str | None = None) -> str:
    """Fail closed instead of bypassing the registry with a direct API call."""
    del system_prompt, user_prompt, model
    raise RuntimeError(MIGRATION_MESSAGE)


def main() -> int:
    parser = argparse.ArgumentParser(description="Retired OJW direct-provider client")
    sub = parser.add_subparsers(dest="command")
    legacy = sub.add_parser("openai", help="retired; use provider_gateway.py")
    legacy.add_argument("--system", required=True, help=argparse.SUPPRESS)
    legacy.add_argument("--prompt", required=True, help=argparse.SUPPRESS)
    legacy.add_argument("--model", help=argparse.SUPPRESS)
    sub.add_parser("test", help="retired; does not make a network request")
    args = parser.parse_args()

    if args.command in {"openai", "test"}:
        print(MIGRATION_MESSAGE, file=sys.stderr)
        return 2
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
