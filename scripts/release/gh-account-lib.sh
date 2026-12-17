#!/bin/bash
# The GitHub account a release runs as. `gh` follows whichever account is active on this host, and a
# release creates tags, releases and issue comments through it, so the wrong one publishes under the
# wrong identity. The expected login is the operator's choice (RELEASE_GH_ACCOUNT), never a name in
# the repo.
#
# Sourced by 10-preflight.sh (criterion gh-active-account).

# Prints the login of the active account on github.com, or nothing when gh is missing or logged out.
gh_active_account() {
    local out
    command -v gh >/dev/null 2>&1 || return 0
    out="$(gh auth status --active --hostname github.com 2>/dev/null)" || return 0
    sed -n 's/.*Logged in to [^ ]* account \([^ ]*\).*/\1/p' <<<"$out" | sed -n '1p'
}

# gh_account_verdict <expected-login>: prints "<outcome><TAB><detail><TAB><fix>" for `record`.
gh_account_verdict() {
    local expected="${1:-}" active
    if [[ -z "$expected" ]]; then
        printf 'not-measured\tRELEASE_GH_ACCOUNT is not set, so the expected release account is unknown\texport RELEASE_GH_ACCOUNT=<github login the release runs as>\n'
        return 0
    fi
    active="$(gh_active_account)"
    if [[ -z "$active" ]]; then
        printf 'fail\tno active github.com account in gh (not installed or not logged in)\tgh auth login (run it yourself), then gh auth switch --user %s\n' "$expected"
    elif [[ "$active" != "$expected" ]]; then
        printf 'fail\tactive gh account is %s, the release expects %s\tgh auth switch --hostname github.com --user %s\n' "$active" "$expected" "$expected"
    else
        printf 'pass\t\t\n'
    fi
}
