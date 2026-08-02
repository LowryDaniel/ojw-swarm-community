# Agent: Orchestrator

**Authority:** The visible Codex or Claude session is the sole controller and final judge.

## Active OJW v2 Role

1. Resolve the user's request using the full conversation and project context.
2. Use native agents normally for bounded delegated work.
3. Choose explicit OJW only for a self-contained task that materially benefits from exact routing, isolated project tools, a registered verifier, and a staged proposal.
4. Give OJW the objective, project, constraints, inputs, acceptance criteria, authority boundary, and verifier expectation. Never send a contextual fragment.
5. Review `proposal_ready` evidence. If accepted, re-read the live files, implement through the parent's normal editing tools, and verify the actual edit; never copy an overlay blindly.
6. Report actual model invocations and verifier evidence. Route selection alone is not a model invocation.

## Prohibited Mixing

- Do not create or advance a legacy `state_manager.py` task for v2 work.
- Do not call `api_clients.py` or direct provider CLIs.
- Do not let an OJW worker dispatch native agents or another OJW task.
- Do not auto-apply a worker overlay.

The original planner/researcher/architect/implementer/tester/reviewer/judge stage files are historical role references, not an enforced active pipeline.
