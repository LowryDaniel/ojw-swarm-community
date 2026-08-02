---
name: ojw-dispatch
description: Route suitable substantive local implementation, debugging, security, architecture, or verification work through OJW's isolated v3 worker and judge pipeline when explicit packet dispatch adds value.
---

# OJW Dispatch

OJW is a parent-orchestrated evidence pipeline. The visible Codex task keeps conversation context, declares the capability envelope, owns live edits, and delivers the outcome. Automatic use is a parent decision, never a lifecycle hook.

## Preconditions

- Resolve the current conversation into a self-contained goal with project, constraints, and success criteria. Never pass a context-dependent fragment such as `do that`, `continue`, or `trigger it`.
- Choose `read` or `propose-write` from the parent's authority decision. Prompt nouns and negative constraints do not grant or remove authority.
- Read-only audits may inspect the workspace root, unregistered projects, and OJW itself. Do not dispatch OJW-control, instruction-file, credential-store, external, destructive, financial, or device writes.
- Use OJW automatically for substantive implementation/debug/security/architecture work when exact routing or isolation adds value. Skip direct answers, status, trivial chat, and work faster to perform inline.
- Do not use the legacy `state_manager.py` pipeline.

## Dispatch

Use the checkout-local community wrapper. It keeps OJW off until explicitly
enabled and never reuses a global installed runtime:

```bash
python3 -m scripts.community mode on
python3 -m scripts.community dispatch --cwd "$(pwd)" --operation read --wait 1200 --packet examples/first-read-packet.json
```

For a safe local implementation proposal, replace `read` with `propose-write`. Send the complete task packet over stdin using the execution session. Do not place the prompt in argv, a shell literal, or a persisted temporary file.

A read-only task may finish as `completed`. A write task must finish as `proposal_ready`; OJW never applies it automatically. Registered verifier evidence is preferred. An unregistered project proposal must say `verification_level=independent_review` and receives full parent verification after implementation.
If the command reports `in_progress`, keep waiting on that same task in the current parent turn. Do not return a final response that loses the completion result.
If it reports `returned_to_parent` / `parent_controller`, immediately continue the safe in-scope task with parent tools; this is delegation refusal, not a user gate. If a worker fails before model tokens because of transient child infrastructure, use one bounded recovery or native-agent fallback, then continue rather than asking Dan to repair OJW first.

## Parent Review

For `proposal_ready`:

1. Read the declared operation, route, proposed files, overlay hash, verification level, registered-verifier evidence when present, independent verdict, and remaining risk.
2. Reject or rerun if the evidence does not meet the task's acceptance criteria.
3. OJW has no live-apply command. When a proposal passes and the action is within standing authority, re-read the live files and implement the accepted change through normal bounded editing tools in the same turn. Do not blindly copy an overlay into the checkout.
4. Run the owning project's verifier against the parent's actual edit. Treat the OJW verifier as proposal evidence, not proof of the final live state.

## Resume

Inspect or wait for an explicit task through the checkout-local controller:

```bash
OJW_RUNTIME_DIR="$PWD/.ojw-runtime" OJW_WORKSPACE_ROOT="$PWD" \
  python3 scripts/ojw_controller.py status <task-id>
OJW_RUNTIME_DIR="$PWD/.ojw-runtime" OJW_WORKSPACE_ROOT="$PWD" \
  python3 scripts/ojw_controller.py wait <task-id> --timeout 1200
```

Never create a second task to resume the first one.

## Result

Report the task ID, actual model-backed roles invoked, proposal verifier evidence, whether the parent independently implemented and verified the accepted change, and any remaining decision. Do not describe route selection as a model invocation. Do not report a parent return as though the user's task itself were blocked.
