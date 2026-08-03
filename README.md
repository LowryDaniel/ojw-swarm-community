# OJW Swarm

OJW Swarm is an always-ready orchestration layer for Codex and Claude Code.
It turns a substantial task into a coordinated piece of work: the lead model
keeps hold of the goal, specialist workers investigate or implement, verifiers
check objective evidence, and an independent judge assesses the result before
one answer comes back to you.

It is built on the familiar multi-agent idea, but makes it practical for real
work: it decides when parallel work is worthwhile, keeps dependent work in
order, records the evidence behind important results, and can hand a task to
the other signed-in control CLI if the first reaches a quota or rate limit.

## Why OJW

Most agent swarms stop at “ask several models.” OJW adds the operating
discipline that makes that useful:

- **One accountable lead.** The visible Codex or Claude session retains the
  goal, context, final choice, and final answer.
- **Purposeful delegation.** Straightforward work stays direct; independent
  research, competing approaches, and bounded implementation work can use the
  right topology instead of a fixed fan-out.
- **Evidence before acceptance.** A worker finishing is a claim, not proof.
  OJW runs deterministic checks where possible and uses an independent judge
  for substantive results.
- **Provider continuity.** With both Codex and Claude Code signed in, a quota
  or rate-limit failure can move the affected role to the other available CLI.
- **Controlled effort.** Workers have scoped packets, token budgets, and retry
  limits so coordination improves the result rather than becoming a runaway
  conversation.

## How it works

1. Give OJW a task packet describing the goal and scope.
2. The lead selects direct, sequential, parallel, or hybrid execution.
3. Workers return evidence; verifiers and judges assess it when the task calls
   for them.
4. The lead combines the passing work and returns one coherent result.

The core pattern is **Orchestrator → Worker → Judge**. OJW extends it with
verification, provider-aware routing, bounded retries, and an explicit final
decision owner. See the [v3 coordination contract](docs/COORDINATION_CONTRACT.md)
for the technical model.

## Quick start

You need Python 3.10+ and one signed-in control CLI:

- [Codex CLI setup and commands](https://learn.chatgpt.com/docs/developer-commands.md?surface=cli)
- [Claude Code setup](https://docs.anthropic.com/en/docs/claude-code/getting-started)

```bash
git clone https://github.com/LowryDaniel/ojw-swarm-community.git ojw-swarm
cd ojw-swarm
bash scripts/bootstrap.sh
source .venv/bin/activate

# Confirms your local control CLIs and OJW capability.
python3 -m scripts.community doctor --human

# Run the included bounded read-only task.
python3 -m scripts.community dispatch \
  --cwd "$PWD" \
  --operation read \
  --wait 1200 \
  --packet examples/first-read-packet.json
```

OJW is ready after installation; there is no separate enable/disable step.
The community checkout keeps its task state under `.ojw-runtime/`, separate
from any installed Codex runtime.

For a fuller first run, including macOS and provider details, see
[QUICKSTART.md](QUICKSTART.md).

## Models and provider handoff

Codex CLI or Claude Code provides the trusted control plane. If both are
signed in, OJW detects account authentication, quota, and rate-limit failures,
records the unavailable provider locally, retries the affected role once on
the other CLI, and avoids that provider until its cooldown expires.

Optional supported API gateways can add advisory research or review capacity.
They are never silently promoted into the lead, coding, verification, or final
judgment roles. Run these commands when you want to inspect the available
provider stack:

```bash
python3 -m scripts.community onboarding --human
python3 -m scripts.community seats --human
```

See [provider support](docs/PROVIDER_SUPPORT.md) for supported gateways and
their role boundaries.

## Task types

- **Read:** research, diagnosis, or inspection without editing the target.
- **Propose-write:** prepares an isolated change proposal for review and
  verification; the lead applies accepted changes deliberately.

Start with the included read packet, then adapt the example to your task. OJW
uses explicit packets so it can coordinate models with the right scope and
evidence rather than guessing what authority a task needs.

## Development

```bash
python3 -m pytest -q
python3 -m ruff check .
python3 -m scripts.community doctor --human
```

See [CONTRIBUTING.md](CONTRIBUTING.md) and the
[release checklist](docs/RELEASE_CHECKLIST.md) for contribution and release
requirements.
