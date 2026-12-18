#!/bin/bash
# Seed the #1337 synthetic dataset (Postgres only) into an ISOLATED stack.
#
#   ./scripts/bench/seed-query-review.sh --fresh perf1337                      # full default shape
#   ./scripts/bench/seed-query-review.sh --fresh perf1337 --files 1000 --users 50
#
# A thin alias of `scripts/bench/scale-data.sh seed-rows`: that wrapper resolves the --fresh stack's
# observed ports and mints the proof that `python -m app.scripts.scale_dataset` checks before it
# writes (backend/app/scripts/scale_dataset/isolation.py). The query review design notes.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
    sed -n '2,8p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
    exit 0
fi
exec "${SCRIPT_DIR}/scale-data.sh" seed-rows "$@"
