#!/bin/bash
# Refuse a rehearsal before it starts when the host holds residue every scenario's preflight refuses.
#
# 65-rehearse.sh runs it once, before Scenario D, in the full stage and in --cold-cache-only. It asks
# the questions of lib/guardrails.sh's gr_preflight (gr_preflight_stage_residue): after the same reap
# of stacks whose recorded owner is dead, it looks for stock data volumes no scenario may remove,
# running containers on the stock names, and other listeners on ports 5173-5180. Rehearsal run 5
# found that residue in Scenario A, after Scenario D had spent 448 s, and every later scenario failed
# on it too. Removes nothing else.
#
#   OT_REHEARSE_LIVE_NAMES="<names>" ./scripts/release-tests/rehearse-preflight.sh
#
# OT_REHEARSE_LIVE_NAMES lists the live stack's containers, one per line: the stage stops that stack
# itself, so neither its containers nor its ports are residue.
#
# Exit: 0 nothing in the way · 3 residue found (each finding and its cleanup command on stderr) ·
#       2 misuse

set -euo pipefail

case "${1:-}" in
    "") ;;
    -h | --help)
        sed -n '2,/^$/p' "$0" | sed 's/^# \{0,1\}//'
        exit 0
        ;;
    *)
        echo "usage: $0 [--help]" >&2
        exit 2
        ;;
esac

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="${REPO_ROOT:-$(cd "$SCRIPT_DIR/../.." && pwd)}"
export REPO_ROOT
GR_REPO_ROOT="${GR_REPO_ROOT:-$REPO_ROOT}"
export GR_REPO_ROOT
# guardrails.sh needs a scenario identity to source; this check starts nothing and claims nothing.
TEST_SCENARIO="stage-preflight"
TEST_PROJECT_NAME="ot-reltest-stage-preflight"
TEST_ROOT="/tmp/ot-reltest-stage-preflight"
TEST_LABEL="com.opentranscribe.release-test=stage-preflight"
TEST_PORTS=""
# shellcheck source=lib/guardrails.sh
source "$SCRIPT_DIR/lib/guardrails.sh"

gr_preflight_stage_residue || exit 3
