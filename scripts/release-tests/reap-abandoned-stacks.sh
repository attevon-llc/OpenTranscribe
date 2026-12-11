#!/bin/bash
# Tear down every release-test compose project whose recorded owner is no longer alive.
#
# Each scenario records the project it starts (lib/stack-ownership.sh) before its first `up` and
# holds an flock on the record while it runs. This removes, for each record whose lock nobody
# holds, that project's release-test containers, then its volumes (each re-checked for the
# .opentranscribe-live-data marker and for holders), then its networks, after saving the stack's
# state and logs under the dead run's TEST_ROOT/at-reap/. A project without a record, or whose
# owner is alive, is never touched; otfresh-*, the dev stack and the homepage project never can be.
#
# 65-rehearse.sh runs it from its EXIT path; scenario preflights and --cleanup run the same
# function. Run it by hand after a rehearsal was killed:
#
#   ./scripts/release-tests/reap-abandoned-stacks.sh
#
# Exit: 0 nothing recorded is left · 1 a recorded project could not be fully removed (see the
#       warnings; its record stays) · 2 misuse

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
# guardrails.sh needs a scenario identity to source; this tool starts nothing and claims nothing.
TEST_SCENARIO="reap"
TEST_PROJECT_NAME="ot-reltest-reap"
TEST_ROOT="/tmp/ot-reltest-reap"
TEST_LABEL="com.opentranscribe.release-test=reap"
TEST_PORTS=""
# shellcheck source=lib/guardrails.sh
source "$SCRIPT_DIR/lib/guardrails.sh"

gr_reap_abandoned_stacks
