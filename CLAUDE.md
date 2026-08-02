# OJW Swarm - Claude compatibility

This repository supports a signed-in Claude CLI as an optional control-plane
profile. The visible session remains the controller and final decision maker.

- Use native Claude Code normally unless an explicit, self-contained OJW packet
  adds useful isolation or verifier evidence.
- Run the checkout-local community wrapper, not a global hook or installed
  runtime.
- Treat `proposal_ready` as evidence to review, never permission to mutate a
  live project.
- Do not enable an external provider merely because a credential is present.

See `README.md` for the checkout-local on/off switch and supported setup.
