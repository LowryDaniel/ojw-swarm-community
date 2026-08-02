# Contributing

Start from a clean checkout and keep runtime state local:

```bash
bash scripts/bootstrap.sh
source .venv/bin/activate
python3 -m pytest -q
python3 -m ruff check scripts tests
```

Do not commit `config/.env`, keys, task results, `.ojw-runtime/`, model
responses, or production-project material. Proposals remain isolated until a
maintainer reviews, applies, and verifies a live change.

Changes to provider routing must preserve the trust-tier policy: an API gateway
may not become a control-plane, worker, verifier, judge, or jury provider.

Use a focused pull request with tests and a short explanation of the user-facing
behaviour change.
