# OJW Swarm quick start

OJW is ready to coordinate work as soon as this checkout is installed. It
keeps the main goal with your Codex or Claude Code session and brings in
workers, verifiers, and judges when a task benefits from them.

## Before you start

- Python 3.10 or newer.
- A signed-in Codex CLI or Claude Code CLI.
- macOS for the full isolated proposal-verifier path. On other systems, start
  with read-only packets; Windows is not supported in this release.

Install and sign in using the official guides:

- [Codex CLI setup and commands](https://learn.chatgpt.com/docs/developer-commands.md?surface=cli),
  then run `codex login`.
- [Claude Code setup](https://docs.anthropic.com/en/docs/claude-code/getting-started),
  then run `claude` and complete its sign-in flow.

## Install

```bash
git clone https://github.com/LowryDaniel/ojw-swarm-community.git ojw-swarm
cd ojw-swarm
bash scripts/bootstrap.sh
source .venv/bin/activate
python3 -m scripts.community doctor --human
```

`doctor` checks the local tools OJW can use. It does not make a provider call.

## Run your first OJW task

The included example is a bounded read-only task. It shows the basic OJW
cycle—lead, worker evidence, verification, and final result—without editing
your project.

```bash
python3 -m scripts.community dispatch \
  --cwd "$PWD" \
  --operation read \
  --wait 1200 \
  --packet examples/first-read-packet.json
```

To use OJW on your own project, copy the example packet, describe the goal,
and set `--cwd` to that project. Use `read` for research or diagnosis and
`propose-write` when you want an isolated change proposal reviewed before the
lead applies it.

## More models when they help

If both Codex and Claude Code are signed in, OJW can use them for different
roles and continue through the other CLI if one reaches a quota or rate limit.
It keeps simple tasks direct and adds workers or parallel branches only when
they add coverage, speed, or a genuinely independent review.

Optional supported API gateways can contribute advisory research and review.
To see the available options and the recommended seats:

```bash
python3 -m scripts.community onboarding --human
python3 -m scripts.community seats --human
```

See [docs/PROVIDER_SUPPORT.md](docs/PROVIDER_SUPPORT.md) for the supported
provider list and [docs/COORDINATION_CONTRACT.md](docs/COORDINATION_CONTRACT.md)
for the orchestration model.
