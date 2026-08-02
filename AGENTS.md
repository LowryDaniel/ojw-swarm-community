# Codex instructions - ojw-swarm

This community release is self-contained. Read `README.md`, this file, and
the active v3 control-plane code before changing behaviour.

`README.md`, this file, and the OJW v3 control plane are authoritative. Legacy v2 and pre-v2 pipeline files are compatibility references only.

## OJW v3 control plane

- The visible parent Codex session is the persistent orchestrator. It owns the goal and context, decomposition, topology, candidate selection or combination, replanning, final delivery, and direct fallback.
- All other roles are headless: workers, deterministic verifiers, judges, and optional external advisers. A worker's `completed` status is only a claim, never acceptance.
- `Ultra` is the highest reasoning effort and the target for the visible orchestrator. Effort is chosen independently of execution topology.
- Every substantive worker result is evaluated: run the registered deterministic verifier first when available, then an independent pointwise judge. An empty infrastructure failure is recorded as not judgeable rather than spending a model call.
- Judges decide whether a result meets named criteria; they do not choose the winner. The parent orchestrator selects or combines passing candidates using its wider context. Any combined result is judged again before delivery.
- Use sequential execution for dependent steps, parallel sectioning for independent research or ideas, parallel alternatives for competing approaches, and a hybrid dependency graph when both apply. Research normally uses three workers, bounded to two through four.
- The primary judge reviews every substantive result. Use a diverse jury only for uncertainty, deterministic-versus-semantic conflict, difficult final acceptance, or explicit ambiguity. A jury cannot turn insufficient evidence into a pass.
- Do not use `remaining_risk` to choose, rank, retry, or terminate v3 work. Legacy records may retain the field as historical data only.
- Retry by plan and cohort: up to three plans, four cohorts per plan, and twelve cohorts total. Replan after three consecutive no-progress semantic cohorts; later plans use a stronger supported model or effort. Infrastructure failures are recovered separately and do not consume semantic stalls.
- On exhaustion, return `orchestrator_fallback_required` with all evidence. The visible parent at Ultra directly investigates and submits its own result to final judgment; semantic failure alone is not a terminal outcome.
- External providers are optional adaptive diversity for research, review, or jury evidence. Correctness must not depend on them.
- Reads and isolated proposal overlays remain separate from live application. OJW stages proposals only; the parent owns every live edit and verification of that edit.
- Preserve legacy CLI compatibility. New work uses a v3 packet over stdin, a root task ledger, an append-only progress ledger, explicit status states, and `judge-final` for a final combined result.
