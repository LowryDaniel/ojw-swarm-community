# Provider support

OJW supports two distinct provider classes.

## Control-plane CLIs

A signed-in Codex CLI or Claude CLI can be selected for controller, worker,
verifier, and judge roles. Install and authenticate those tools using their
official instructions. OJW does not manage their accounts or credentials.

## Optional API gateways

The gateway adapter currently supports OpenAI Chat Completions-compatible APIs
only. A key for another protocol is not automatically usable. A recognised key
is merely disabled local evidence until a reviewed configuration entry supplies
the adapter, allowed host, trust tier, cost policy, and conformance result.

API gateways are permanently advisory-only in this release. They may be used
for `researcher`, `reviewer`, or `draft_worker` evidence; they cannot
control, implement, verify, judge, or approve a change.

Provider pricing, free tiers, rate limits, and availability change. Check the
provider's current terms before creating an account or entering a key. Never
add a payment method merely to make OJW work. Use
`python3 -m scripts.community onboarding` for local, non-invoking guidance and
`python3 -m scripts.community seats` for recommendation-only planning.

After adding a reviewed key, a user must explicitly confirm that the relevant
account has no payment method or paid fallback:

~~~bash
python3 -m scripts.community attest groq --confirm-no-payment-method
~~~

The command stores an expiring record in the ignored
`config/provider-attestations.local.json` file. It does not inspect the account,
prove present pricing, or change a provider's advisory-only trust boundary.
Without that record, OJW will not select an API gateway even if a key is
detected.
