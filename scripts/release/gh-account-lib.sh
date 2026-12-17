#!/bin/bash
# The GitHub account a release runs as. `gh` follows whichever account is active on this host, and a
# release creates tags, releases and issue comments through it, so the wrong one publishes under the
# wrong identity. An operator may pin the expected login with RELEASE_GH_ACCOUNT (optional); no name lives in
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

# gh_account_verdict [expected-login]: prints "<outcome><TAB><detail><TAB><fix>" for `record`.
# Logged in passes and names the login; RELEASE_GH_ACCOUNT (optional) adds a comparison.
gh_account_verdict() {
    local expected="${1:-}" active
    active="$(gh_active_account)"
    if [[ -z "$active" ]]; then
        printf 'fail\tno active github.com account in gh (not installed or not logged in)\tgh auth login (run it yourself)\n'
    elif [[ -n "$expected" && "$active" != "$expected" ]]; then
        printf 'fail\tactive gh account is %s, the release expects %s\tgh auth switch --hostname github.com --user %s\n' "$active" "$expected" "$expected"
    else
        printf 'pass\tactive gh account: %s\t\n' "$active"
    fi
}
