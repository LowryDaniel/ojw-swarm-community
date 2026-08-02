# Model routing

The machine-readable source of truth is
`config/model-routing-policy.json`. It contains named Codex and Claude CLI
profiles and selects the active profile in this order:

1. `OJW_ROUTING_PROFILE`
2. `active_profile` in the policy file
3. `codex`

Model choice and effort are routing details. They never grant authority. The
task packet, trust tier, operation (`read` or `propose-write`), sandbox, and
registered verifier decide what an invocation may do.

The default community path is a signed-in Codex or Claude CLI. Optional
OpenAI-compatible API gateways are advisory-only: they may research, review,
or draft, but cannot become controller, worker, verifier, judge, or jury
seats. A recommendation from `python3 -m scripts.community seats` does not
enable a provider or change a route.

Before changing a profile, run:

```bash
python3 -m pytest -q tests/test_routing_policy.py tests/test_provider_gateway.py
python3 scripts/routing_policy.py
```
