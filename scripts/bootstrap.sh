#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

cd "$ROOT_DIR"

if ! command -v python3 >/dev/null 2>&1; then
  echo "ERROR: python3 is required" >&2
  exit 1
fi

if [ ! -d ".venv" ]; then
  python3 -m venv .venv
fi

source .venv/bin/activate
python -m pip install --upgrade pip >/dev/null
python -m pip install -r requirements.txt

mkdir -p logs state config

if [ ! -f "config/.env" ] && [ -f "config/.env.example" ]; then
  cp config/.env.example config/.env
  echo "Created optional config/.env from template. API keys are not required for normal CLI use."
fi

echo "Bootstrap complete."
echo "Next: source .venv/bin/activate && run python3 -m scripts.community doctor --human"
echo "For the complete first-run guide, see QUICKSTART.md."
