# OJW v3 coordination contract

## Roles

The visible parent Codex session is the only orchestrator. It is persistent and owns goal/context, decomposition, execution topology, candidate selection or combination, replanning, final delivery, and direct fallback. `Ultra` is the highest reasoning effort and is the orchestrator target.

Workers, deterministic verifiers, independent judges, jury reviewers, and optional provider advisers are headless. Their outputs are evidence for the parent, not final authority.

## Packet and ledgers

New work is dispatched as a v3 packet on stdin with stable criteria IDs, constraints, context references, declared operation, topology, subtasks or dependencies, and output contracts. Legacy CLI inputs remain compatible.

Every root task owns a `task-ledger.json` and append-only `progress-ledger.jsonl`. Progress records scheduling, worker returns, deterministic verification, judgments, plan/cohort transitions, and terminal or fallback state. Linked recovery uses `--recovery-of` without breaking root lineage.

## Scheduling

- `sequential`: use when a later step needs the prior result.
- `parallel_section`: use for independent research or idea sections; default research cohort is three workers, allowed range two through four.
- `parallel_alternatives`: use when competing approaches should be compared.
- `hybrid`: schedule ready nodes from a dependency graph while preserving dependencies.

Effort is independent of topology. Do not reserve parallelism for a named effort tier.

## Verification, judgment, and selection

Every substantive worker result produces one judgment event. First run the deterministic verifier when the project has one. Then run an independent pointwise judge against the packet criteria. A process-level failure with no usable output records an automatic `not_judgeable` infrastructure judgment instead of consuming a model call.

The judge does not choose a winner. It records criterion verdicts, evidence, feedback, uncertainty, and newly established facts. The orchestrator considers all passing candidates and may select or combine them. Any combined final output must be submitted through `judge-final <root-task-id>` and pass before delivery.

For a write result, final selection names exactly one passing `selected_route_id` and retains that branch's overlay. A genuine combination names every passing `source_route_ids` entry and supplies bounded complete `{path, content}` files, which are staged into a new lineage-recorded final overlay. A direct parent fallback after exhaustion also supplies fresh bounded files but cannot reuse failed candidate ids. Every path rechecks exact live-base preconditions, runs the registered verifier when present, exposes that deterministic evidence to final judgment, and stops at `proposal_ready`; no final-judgment path applies live files.

The primary judge handles every substantive return. Trigger a diverse jury only for material uncertainty, conflict between deterministic and semantic evidence, difficult final acceptance, or explicit ambiguity. A jury tie, insufficient vote, or deterministic failure veto is uncertain, never pass. Blind worker/model/provider identity and candidate ordering where practical.

Do not use `remaining_risk` as a v3 decision signal. It is legacy-only metadata.

## Retry and fallback

A cohort is one scheduled round in a plan. Progress requires a newly passed criterion, better required evidence, a verified missing fact, or an actionable narrowed blocker. Retry limits are three plans, four cohorts per plan, and twelve cohorts total. Replan after three consecutive no-progress semantic cohorts. Each later plan escalates to a stronger supported model or effort.

Infrastructure failures are retried or rerouted separately and do not count as semantic stalls. When the budget is exhausted, emit `orchestrator_fallback_required` with the full packet, candidate outputs, verifier evidence, judgments, and ledger history. The visible parent at Ultra investigates directly and submits its answer to final judgment. Only an exact external blocker may end the task without a judged result.

## Proposal boundary

Workers may read within the declared envelope and stage `propose-write` output only in isolated overlays tied to base hashes. OJW never applies a proposal to the live checkout. The parent re-reads, applies, and verifies any accepted live change.

The typed parent operation outranks prompt subject nouns, but never widens the available
tools. Proposal staging remains bounded to the exact owning project, including
`projects/<collection>/<project>` layouts, and rejects collection-root writes,
cross-project paths, every symlinked/non-directory parent component, instruction or
control files, sensitive paths, and secret-like content.

External providers are optional adaptive diversity for research, review, or jury roles. No success path may depend on their availability.
