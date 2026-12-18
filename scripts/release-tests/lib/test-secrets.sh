#!/bin/bash
# Where the release rehearsal's secrets file is, from any checkout. Sourced by the scenario scripts and
# scripts/release/10-preflight.sh; installs no trap and never prints a value.
#
# scripts/release-tests/.env.test-secrets is git-ignored, so it exists per checkout: a git worktree
# (where the release lanes run) has none of its own while the main checkout holds the operator's.
# Candidates, in order: this checkout's file, then the main checkout's, found through
# `git rev-parse --git-common-dir` like scripts/test/testrun-registry.sh does. A candidate that sets a
# non-empty HUGGINGFACE_TOKEN wins over one that does not, so an empty template left in a worktree by
# an older harness cannot hide the operator's filled file.
#
# What reads it: HUGGINGFACE_TOKEN is needed ONLY by Scenario B, whose FROM releases (v0.6.x and
# older) load the gated PyAnnote community-1 pipeline with it. The release under test is ungated end to
# end (engine/models/manifest.toml), so Scenarios A, C and D run without it. The LLM keys in the file
# are optional everywhere.
#
#   ts_secrets_candidates        the candidate paths, one per line (existing or not)
#   ts_secrets_file              the file to use: 0 and its path, or 1 and nothing when none exists
#   ts_secrets_has_hf_token F    true when file F sets a non-empty HUGGINGFACE_TOKEN
#   ts_load_secrets              source the file ts_secrets_file picks; 1 when there is none

_TS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

ts_secrets_candidates() {
    local own="$_TS_DIR/.env.test-secrets" common main
    printf '%s\n' "$own"
    common="$(git -C "$_TS_DIR" rev-parse --path-format=absolute --git-common-dir 2>/dev/null || true)"
    [[ -n "$common" ]] || return 0
    main="$(dirname "$common")/scripts/release-tests/.env.test-secrets"
    [[ "$main" == "$own" ]] || printf '%s\n' "$main"
}

ts_secrets_has_hf_token() {
    grep -qE '^[[:space:]]*(export[[:space:]]+)?HUGGINGFACE_TOKEN=["'\'']?[^"'\''[:space:]#]' "$1" 2>/dev/null
}

ts_secrets_file() {
    local f first=""
    while IFS= read -r f; do
        [[ -f "$f" ]] || continue
        if ts_secrets_has_hf_token "$f"; then
            printf '%s\n' "$f"
            return 0
        fi
        [[ -n "$first" ]] || first="$f"
    done < <(ts_secrets_candidates)
    [[ -n "$first" ]] || return 1
    printf '%s\n' "$first"
}

ts_load_secrets() {
    local f
    f="$(ts_secrets_file)" || return 1
    # shellcheck source=/dev/null
    source "$f"
}
