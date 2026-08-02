---
name: afk-mode
description: Start an unattended Codex AFK work block with generic effort routing. Hard-gated: requires a one-line goal with a testable kill criterion, writes `.afk/` status artifacts, continues via Codex heartbeat automation when needed, and stops for irreversible actions, scope expansion, or impasse.
---

# AFK Mode

This repository-local guide is self-contained. Do not assume a host-specific
skill, hook, or installed runtime exists.

## Contract

Require one sentence containing:

- the goal
- the testable kill criterion

Usage:

```text
afk "<goal>; done when <testable condition>"
```

Refuse vague goals.

## Preflight

1. Read local instructions: `AGENTS.md`, `COORDINATION.md`, `AFK_PROTOCOL.md`, `SPEC.md`, or `ai/POLICY.md` when present.
2. Stop immediately if `.afk-disabled` or `state/watcher_disabled.flag` exists.
3. Create `.afk/` in the active project root and keep AFK artifacts there: `PLAN_YYYY-MM-DD.md`, `STATUS.md`, `HANDOFF_*`, `CHECKPOINT_FOR_DAN.md`, and logs.
4. Add `.afk/` to `.gitignore` if it is not already ignored.
5. Check `codex --version` for audit only.
6. Append one status line:

```text
started=YYYY-MM-DD HH:MM | goal=<goal> | kill-crit=<criterion> | routing=codex:auto
```

## Effort Routing

Use generic Codex effort tiers. Do not hard-code vendor or dated model names in plans, status files, handoffs, or subagent prompts.

- `light`: mechanical checks, file inventory, formatting, status writes, log summarization, simple docs updates, deterministic command execution.
- `standard`: normal implementation, careful edits, test repair, bounded debugging, multi-file synthesis with clear scope.
- `deep`: architecture, root-cause debugging, security-sensitive changes, cross-system reasoning, high-blast-radius decisions, and impasse resolution.

If two effort tiers could competently do the task, choose the cheaper one and record the escalation condition in `.afk/PLAN_YYYY-MM-DD.md`.

## Execution

1. Write `.afk/PLAN_YYYY-MM-DD.md` with the queue, scope boundaries, verification commands, and kill criterion copied verbatim.
2. Work the queue directly in the current Codex thread unless Dan explicitly requested OJW/subagents/parallel work or the project protocol requires them.
3. Use the effort routing table for every task and subagent.
4. After each material step, append a compact line to `.afk/STATUS.md`.
5. Run verification before marking the kill criterion met.

## Provider Pairing

For a non-trivial AFK packet, use the protected Codex route and its registered verifier. The OJW controller may add one hard-free advisory call through Groq, Cerebras, SambaNova, or OpenRouter; do not call providers directly or duplicate the controller's selection.

## Heartbeats

When work must continue later in this same thread, use the Codex automation tool. Use short cadence only for early liveness checks and longer cadence for steady unattended continuation.

## Hard Gates

Stop, write `.afk/CHECKPOINT_FOR_DAN.md`, and report to Dan when any gate fires:

- kill criterion met
- irreversible action needed: deploy, publish, submit, send, transfer, delete, force-push, reset hard
- scope expansion needed
- same task fails after two changed attempts
- kill-switch flag appears
- credentials or external service access is missing

Usage limits are not failures. Record the limit in `.afk/STATUS.md`, schedule a heartbeat after the reset window when possible, and continue later.

## Ending

At the end, write `.afk/CHECKPOINT_FOR_DAN.md` with what completed, proof or verification, what remains, and any decision needed from Dan.
