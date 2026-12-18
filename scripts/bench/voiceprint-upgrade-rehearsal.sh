#!/usr/bin/env bash
# The Wave E (v3/v4 -> community-1) upgrade rehearsal harness: gate GE as commands.
#
#   seed-copy --fresh N --from-live   R1: copy the live library into a fresh stack (read-only on live)
#   seed-corpus --fresh N --hours H   R2: AMI+ICSI on a v0.7.0 fresh stack, some speakers named
#   make-v3 --fresh N                 R3: turn a seeded v4 copy into a v3 one (synthetic vectors)
#   upgrade --fresh N                 start that stack on the v0.8.0 images already built (no build)
#   snapshot --fresh N --out DIR      names, links, reviews, items, indices (before and after)
#   measure --fresh N --out DIR       poll the run, or --probe-label baseline|loaded (R5)
#   force-stop --fresh N              R4: restart a container through opentr.sh (never a signal)
#   inline-cosine --fresh N ...       GE-4: migrated vs inline centroid cosine
#   compare --before D --after D      the GE assertions as an exit code (+ --report ge-report.json)
#
# Every subcommand takes --help; every one that touches a stack takes --dry-run, which prints each
# command and request exactly as a real run would issue it and runs none of them. Stacks are
# `--fresh` only; the images are the ones `./opentr.sh build` already made (pull_policy: never).
# The API needs REHEARSAL_TOKEN, or REHEARSAL_EMAIL and REHEARSAL_PASSWORD (a super_admin).
# This script never reads .env files. Python helpers: scripts/bench/voiceprint_upgrade_rehearsal/.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
py="$root/backend/venv/bin/python"
[ -x "$py" ] || py="$(command -v python3)"

if [ "$#" -eq 0 ] || [ "$1" = "-h" ] || [ "$1" = "--help" ]; then
    sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed '$d; s/^# \{0,1\}//'
    exit 0
fi

# -I would drop PYTHONPATH, so put scripts/ on sys.path for the package and for e2e_bench.
exec env PYTHONPATH="$root/scripts/bench" "$py" -m voiceprint_upgrade_rehearsal.cli "$@"
