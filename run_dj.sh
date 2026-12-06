#!/usr/bin/env bash
# run_dj.sh — start the DJ Ruby daemon from anywhere.
set -euo pipefail

DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"

if [[ ! -f .env ]]; then
    echo "DJ Ruby: .env is missing. Run ./setup.sh first." >&2
    exit 1
fi

if [[ ! -x .venv/bin/python ]]; then
    echo "DJ Ruby: .venv is missing. Run ./setup.sh first." >&2
    exit 1
fi

LOG_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/dj-cara"
mkdir -p "$LOG_DIR"
exec > >(tee -a "$LOG_DIR/dj-cara.log") 2>&1

exec .venv/bin/python -m src.main "$@"
