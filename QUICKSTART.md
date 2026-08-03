# OJW Swarm community quick start

OJW is optional. You can clone and inspect this repository without changing
your normal Codex or Claude Code workflow, adding an API key, or enabling a
provider. OJW starts **off** and only runs after you explicitly enable it for
this checkout.

## Before you start

- Python 3.10 or newer.
- One signed-in control CLI: Codex or Claude Code. An API key is **not**
  needed for this.
- macOS supports the full isolated proposal-verifier path. Linux and other
  non-macOS systems should start with read-only packets because proposal
  verification fails closed. Windows is not supported in this release.

Install and sign in to one control CLI using its official instructions:

- [Codex CLI setup and commands](https://learn.chatgpt.com/docs/developer-commands.md?surface=cli),
  then run `codex login`.
- [Claude Code setup](https://docs.anthropic.com/en/docs/claude-code/getting-started),
  then run `claude` and complete its sign-in flow.

The `doctor` command below detects whether the executable is present. It does
not inspect your account or credentials.

## Install and check the safe default

```bash
git clone https://github.com/LowryDaniel/ojw-swarm-community.git ojw-swarm
cd ojw-swarm
bash scripts/bootstrap.sh
source .venv/bin/activate
python3 -m scripts.community doctor --human
```

You should see that OJW is **OFF**. Stop here if you want to continue using
Codex or Claude Code normally; OJW has made no change to either CLI.

## Try one read-only OJW packet

```bash
# Enables OJW only inside this cloned checkout.
python3 -m scripts.community mode on

# This bundled packet reads README.md and must not modify the project.
python3 -m scripts.community dispatch \
  --cwd "$PWD" \
  --operation read \
  --wait 1200 \
  --packet examples/first-read-packet.json

# Go back to ordinary native use whenever you want.
python3 -m scripts.community mode off
```

The selected signed-in CLI performs the OJW task, so this use is subject to
that account's normal plan, quota, and usage rules. If it reports a quota or
rate limit, OJW records the temporary failure and uses the other signed-in
control CLI when one is available. It never substitutes an API key or starts
metered billing.

## Optional free-key advisory setup

You do not need an API key to use OJW. Optional keys can contribute only to
explicitly permitted advisory research, review, or draft work; they can never
be the controller, coding worker, verifier, judge, or jury.

```bash
# Shows reviewed provider links and local key status. It makes no provider call.
python3 -m scripts.community onboarding --human

# Shows a recommendation; it does not enable or reroute anything.
python3 -m scripts.community seats --human
```

To add a reviewed optional key, copy `config/.env.example` to `config/.env`,
add only a key you intend to use, and leave that file uncommitted. Check the
provider's current plan and make sure the account has no payment method or
paid fallback. Then make the required local confirmation, for example:

```bash
python3 -m scripts.community attest groq --confirm-no-payment-method
```

The confirmation expires, does not inspect billing, and does not grant a
control-plane role. The JSON form of `onboarding` lists the current reviewed
provider signup URLs and declared allowances; plans can change, so treat those
as a prompt to verify the provider's own terms.

For comparisons between standard use and OJW, follow the matched-task process
in [README.md](README.md#optional-ab-evidence-capture). It is a separate local
switch and does not log ordinary CLI usage.
