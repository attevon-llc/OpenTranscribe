#!/usr/bin/env bash
# orphan-check.sh: list orphaned or stuck processes and forgotten throwaway containers of this
# repo. REPORTS ONLY: it never signals anything; it prints a SIGTERM command for a human to run.
#
# Incident, 2026-12-05: two spike-harness children spun at 96% CPU for 16.5 hours after their
# worktree was deleted, and nothing noticed. Every lane and every coordinator wave runs this at
# start and end and reports what it finds (docs/agent-workflow/where-files-live.md).
#
# Lists this user's processes that belong to the repo (cwd, exe or command line under the main
# checkout) and trip any one rule:
#   a  cwd or exe is a deleted path, or sits under .claude/worktrees/<name> that
#      `git worktree list` no longer shows
#   b  runs from .claude/tmp/cargo-target/, .claude/worktrees/, tools/engine-spikes/ or scripts/,
#      was re-parented to PID 1 (or the user's systemd subreaper) and is older than --orphan-age
#   c  older than --max-age, except allowlisted long-runners (see ALLOWLIST in orphan_check.py,
#      each with a reason). Processes inside containers (cgroup docker/containerd) are skipped.
# Containers whose compose project is otfresh-*, otbench-* or ot-testdb-* are listed when older
# than --max-age or when no host process mentions the project.
#
# Per process: PID, PPID, age, CPU% (lifetime average), RSS, cwd, command line (truncated).
#
# Usage: scripts/orphan-check.sh [--max-age SECONDS] [--orphan-age SECONDS] [--no-docker] [--json]
#        scripts/orphan-check.sh --help
# Exit:  0 clean, 1 orphans found, 2 usage error.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

case "${1:-}" in
    -h | --help)
        sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed '$d' | sed 's/^# \{0,1\}//'
        exit 0
        ;;
esac

exec python3 -I "$here/orphan_check.py" "$@"
