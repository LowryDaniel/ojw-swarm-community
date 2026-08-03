# OJW Swarm

OJW is an optional, local orchestration layer for Codex and Claude Code. It
turns one explicit task packet into bounded worker, verifier, and judge work,
then returns evidence to the visible parent. It does not replace normal Codex
or Claude usage, apply changes to your project, install hooks, or enable
providers by itself.

The safe default is ordinary native use. OJW starts disabled and must be
enabled explicitly in this checkout.

New here? Follow the step-by-step [community quick start](QUICKSTART.md).

## What you need

- Python 3.10 or newer.
- A signed-in [Codex CLI](https://learn.chatgpt.com/docs/developer-commands.md?surface=cli)
  or [Claude Code CLI](https://docs.anthropic.com/en/docs/claude-code/getting-started)
  for control-plane work. API keys are not needed for this.
- macOS for the full isolated proposal-verifier path. On other platforms,
  proposal verification fails closed; read-only work remains the supported
  starting point. Windows is not supported in this release.

API keys are optional. You can use normal Codex or Claude CLI authentication
without adding any key.

## Quick start

~~~bash
git clone https://github.com/LowryDaniel/ojw-swarm-community.git ojw-swarm
cd ojw-swarm
bash scripts/bootstrap.sh
source .venv/bin/activate

# No network or provider call. Shows prerequisites and the safe default.
python3 -m scripts.community doctor --human
python3 -m scripts.community mode status
~~~

Bootstrap creates a local virtual environment and an optional config/.env
template. It never asks for, copies, or uploads a key.

To keep using Codex or Claude normally, stop here. OJW remains off.

## Turn OJW on or off

~~~bash
# Opt in for this checkout only.
python3 -m scripts.community mode on

# Run one self-contained read-only packet.
python3 -m scripts.community dispatch \
  --cwd "$PWD" \
  --operation read \
  --wait 1200 \
  --packet examples/first-read-packet.json

# Return to ordinary native use. This blocks future wrapper dispatches.
python3 -m scripts.community mode off
~~~

The switch lives at .ojw-runtime/community-mode.json under this checkout. The
wrapper refuses to use ~/.codex/ojw, so it does not alter an installed Codex
runtime. Turning it off does not cancel an already-running task; use the
controller task cancellation command deliberately if that is needed.

Every dispatched packet declares either read or propose-write. A propose-write
task can only stage an isolated overlay. It never applies the overlay to your
live project; the visible parent must review, make any accepted live edit, and
verify that edit.

## Standard use versus OJW

| Mode | What happens |
| --- | --- |
| Standard | You use Codex or Claude normally. OJW has no involvement. |
| OJW off | The community wrapper refuses new OJW dispatches; normal CLI use is unchanged. |
| OJW on | Only an explicit task packet is routed through OJW. The selected signed-in Codex or Claude CLI remains the control plane. |

The doctor command chooses an available Codex or Claude profile only. An API
key can never be selected as a controller, worker, verifier, judge, or jury
seat.

If both CLIs are installed and signed in, an explicit OJW packet also has
account-level failover. When Codex or Claude reports an authentication, usage,
quota, or rate-limit failure, OJW records that provider in
`.ojw-runtime/provider-state.json`, retries the same seat once on the other
signed-in CLI, and skips the unavailable provider on later seats. Usage-limit
circuits cool down after six hours and rate-limit circuits after 15 minutes;
authentication failures stay disabled until repaired. This handoff never
selects an API key or turns a subscription failure into metered billing.

Claude's account-level usage credits are a separate Anthropic setting: when
enabled, Claude and Claude Code may continue past the included plan allowance
before OJW sees a limit. If you want a hard subscription stop, disable usage
credits under Claude **Settings > Usage**. OJW cannot change that account
setting for you. See Anthropic's
[usage-credit guidance](https://support.claude.com/en/articles/12429409-manage-usage-credits-for-paid-claude-plans).

## Free keys and other providers

Run this command to see reviewed advisory-provider signup guidance:

~~~bash
python3 -m scripts.community onboarding --human
~~~

It does not call a provider, print a credential, spend money, or promise that
a provider still has a free tier. Check the provider's current plan before
signing up or entering a key.

Known optional advisory keys belong in config/.env or your process environment:

~~~text
GROQ_API_KEY=...
CEREBRAS_API_KEY=...
SAMBANOVA_API_KEY=...
OPENROUTER_API_KEY=...
~~~

The file is gitignored. Use config/.env.example as a starting point and never
commit a real key.

Before OJW can use a reviewed advisory key, confirm its account has no payment
method or paid fallback, then make a local, expiring confirmation:

~~~bash
python3 -m scripts.community attest groq --confirm-no-payment-method
~~~

This writes only `config/provider-attestations.local.json`, which is gitignored.
It does not inspect billing, promise a provider remains free, or authorize a
control-plane role. Re-run it after the displayed validity period if the account
is still eligible. `python3 -m scripts.community onboarding` tells you whether a
key, this confirmation, or both are still needed.

OpenAI and Gemini keys are recognized as disabled evidence only. To describe a
different OpenAI-compatible API key, copy
config/known-providers.local.example.json to
config/known-providers.local.json, adapt the environment-variable name, and
keep that local file uncommitted. Discovery does not make a call and does not
authorize the provider. A provider needs a reviewed main-registry entry before
it can be invoked, and even reviewed API providers remain advisory-only.

Read docs/PROVIDER_SUPPORT.md before changing provider configuration. OJW is
not a universal adapter for every vendor protocol or key.

## Provider handoff and automatic stack choice

OJW can coordinate several models when their roles are explicitly authorized:
the signed-in Codex or Claude control plane owns routing, execution,
verification, and judgment; a reviewed free gateway may contribute advisory
research, review, or draft evidence.

The stack planner is deliberately recommendation-only:

~~~bash
python3 -m scripts.community seats --human
~~~

It reads the declared trust rules and any local capability benchmark ledger,
then shows suggested seats. It does not rewrite configuration, enable a key,
or reroute a task. An advisory fanout recommendation remains empty until the
user has made the local confirmation above. This prevents a cheap or impressive free-tier model from
quietly becoming a production-code judge.

## Optional A/B evidence capture

There are two independent local switches:

| Switch | Purpose | Default |
| --- | --- | --- |
| python3 -m scripts.community mode | Routes explicit packets through OJW. | off |
| python3 -m scripts.community compare | Captures one labelled native-versus-OJW evidence pair. | off |

Comparison capture does not watch or log ordinary Codex or Claude use. It only
records an OJW task dispatched through this wrapper while comparison is on, and
a native baseline that you explicitly add. This keeps ordinary usage private
and avoids an always-on benchmark.

Start a labelled comparison before running either side:

~~~bash
python3 -m scripts.community compare on \
  --case-id my-fixed-task-v1 \
  --rubric-id my-fixed-rubric-v1
~~~

Run the exact same deterministic task normally with your usual CLI. Add its
machine-readable result through the wrapper:

~~~bash
python3 -m scripts.community compare native \
  --input path/to/native-run.json
~~~

The minimal native evidence shape is shown in
examples/native-run-record.example.json. It contains a completion status, wall
time, provider-reported token fields, and optionally a deterministic score.
The wrapper never fabricates any of those values.

Now enable OJW and run the equivalent packet. A completed task is captured
automatically; if you dispatch without waiting for it, collect it later:

~~~bash
python3 -m scripts.community mode on
python3 -m scripts.community dispatch \
  --cwd "$PWD" --operation read --wait 1200 \
  --packet examples/first-read-packet.json

# Needed only when the task was still running at dispatch return.
python3 -m scripts.community compare refresh
~~~

If you scored the OJW response with the same deterministic rubric, add that
score explicitly. Do the same for cost only when the provider actually reports
it or you have a real billed amount:

~~~bash
python3 -m scripts.community compare ojw \
  --task-id OJW_TASK_ID \
  --accuracy-score 95 \
  --cost-usd 0.0123
~~~

Write the comparison, then turn capture and OJW off again:

~~~bash
python3 -m scripts.community compare report
python3 -m scripts.community compare off
python3 -m scripts.community mode off
~~~

The report is retained locally after capture is off. It compares wall time,
reported total tokens, cost, and accuracy as OJW minus standard. A missing
value remains null, never zero or an estimate. It refuses to compare different
case IDs or rubric IDs; a verifier or judge verdict is reported separately and
is not converted into accuracy.

The bundled model-effort runner is a native-only diagnostic. Do not compare it
with an unrelated OJW packet: use the same task and rubric on both sides.

## Task packets and safe limits

Start with examples/first-read-packet.json. OJW workers normally get one
bounded dynamic action. A multi-file investigation must explicitly declare an
investigative reason and stays capped. This is intentional: a task that needs
more investigation should return to the visible parent rather than silently
looping.

External advisory access is off unless the packet explicitly declares
external_web_read. A packet without that capability makes no outbound
advisory-provider request, even if a free key is configured.

## Development and release checks

~~~bash
python3 -m pytest -q
python3 -m ruff check .
python3 -m scripts.community doctor --human
~~~

See CONTRIBUTING.md for contribution boundaries and docs/RELEASE_CHECKLIST.md
for the source-only release checks. Do not run scripts/install_codex_hooks.py
unless you intentionally want to manage a separate installed runtime; it is
outside this checkout-local quick start.
