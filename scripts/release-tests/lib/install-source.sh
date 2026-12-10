#!/bin/bash
# Which installer a scenario's one-liner runs, and which ref it installs. Sourced by
# test-fresh-install.sh and test-lite-mode.sh; installs no trap.
#
# Default (and RELEASE_REHEARSE_SOURCE=origin): this checkout's setup-opentranscribe.sh with
# OPENTRANSCRIBE_BRANCH=$TO_BRANCH, the testing-install path; the branch has no signed file list, so
# 65-rehearse.sh exports OPENTRANSCRIBE_ALLOW_UNSIGNED for exactly that branch.
#
# RELEASE_REHEARSE_SOURCE=local: scripts/release/rehearse-local-source.sh exports
# OT_REHEARSE_INSTALL_VERSION (the version under test) and OT_REHEARSE_INSTALLER (HEAD's installer
# whose only difference is the throwaway key that signed the served file list). The one-liner then
# installs OPENTRANSCRIBE_VERSION=<version>, the path a real `--version` user takes, and verifies the
# signed list with no override.
#
#   is_one_liner_ref_env ARRAY   ARRAY=(OPENTRANSCRIBE_VERSION=<v>) or (OPENTRANSCRIBE_BRANCH=<branch>)
#   is_one_liner_script          the installer path to run
#   is_one_liner_describe        "release <v> (signed file list verified)" or "branch <branch>"

is_one_liner_ref_env() {
    local -n _is_out="$1"
    if [[ -n "${OT_REHEARSE_INSTALL_VERSION:-}" ]]; then
        _is_out=("OPENTRANSCRIBE_VERSION=${OT_REHEARSE_INSTALL_VERSION}")
    else
        _is_out=("OPENTRANSCRIBE_BRANCH=${TO_BRANCH:?TO_BRANCH is not set}")
    fi
}

is_one_liner_script() {
    if [[ -n "${OT_REHEARSE_INSTALL_VERSION:-}" ]]; then
        # Both or neither: a version with HEAD's own installer would refuse the throwaway signature.
        [[ -f "${OT_REHEARSE_INSTALLER:-}" ]] || {
            echo "OT_REHEARSE_INSTALL_VERSION is set but OT_REHEARSE_INSTALLER is not a file" >&2
            return 1
        }
        printf '%s\n' "$OT_REHEARSE_INSTALLER"
    else
        printf '%s\n' "$REPO_ROOT/setup-opentranscribe.sh"
    fi
}

is_one_liner_describe() {
    if [[ -n "${OT_REHEARSE_INSTALL_VERSION:-}" ]]; then
        printf 'release %s (signed file list verified)\n' "$OT_REHEARSE_INSTALL_VERSION"
    else
        printf 'branch %s\n' "${TO_BRANCH:-?}"
    fi
}
