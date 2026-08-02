# Security policy

## Reporting a vulnerability

Please use the repository's private vulnerability-reporting channel. Do not
include credentials, personal data, or production project contents in a public
issue.

Include the affected commit, a minimal reproduction, impact, and any suggested
mitigation. Do not disclose the issue publicly until maintainers have had a
reasonable opportunity to ship a fix.

## Security boundaries

- API keys are resolved only from an explicitly named process environment
  variable, a project-local `config/.env`, or macOS Keychain. They are never
  committed, copied into prompts, or handed to workers.
- A discovered key is disabled evidence, not authority. Only a reviewed registry
  entry can invoke a provider, and API gateways remain advisory-only.
- OJW proposals are isolated overlays. It never applies them to a live project.
- The full proposal-verifier path requires macOS sandboxing and fails closed on
  other platforms.
- Copilot execution is disabled by default. When explicitly enabled, it runs
  only in a disposable project copy and remains proposal-only.

## Out of scope

- Defects in upstream providers or third-party libraries. Report those to their
  maintainers as well.
