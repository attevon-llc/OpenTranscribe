#!/bin/bash
# Prove the CHECKED-OUT installer can install and update every PUBLISHED release.
#
# WHY THIS EXISTS (issue #683)
#
# A self-hosted install has two sources and only one of them is pinned:
#
#   setup-opentranscribe.sh  <- served from the DEFAULT BRANCH (the docs one-liner)
#   everything it downloads  <- served from the RESOLVED RELEASE TAG
#
# So the installer is always NEWER than the thing it installs. release-manifest.txt was
# added after v0.4.1 shipped; the new installer asked that tag for a file it had never
# heard of, 404ed, and fail-closed. Every `curl | bash` install died for 22 days and
# nothing noticed, because every test we had validated a tag against ITS OWN checkout.
#
# That is the blind spot this closes. The invariant is a CROSS-REF one and cannot be
# checked from a single tree:
#
#   The scripts at the tip must install every release that resolve_install_ref() can
#   resolve to — which means the newest published GitHub Release, and every older one
#   a user may pin with --version.
#
# HOW IT CHECKS
#
# It runs the REAL shell functions out of the REAL scripts against the REAL GitHub, in a
# throwaway directory. It does not re-implement the download loop; a re-implementation
# would have passed happily throughout the outage.
#
# Usage:
#   ./scripts/guards/verify-install-paths.sh                 # the latest release (CI default)
#   ./scripts/guards/verify-install-paths.sh --all-releases  # every published release
#   ./scripts/guards/verify-install-paths.sh --ref v0.4.1    # one specific tag
#
# Env: GITHUB_TOKEN (optional) raises the API rate limit from 60/hr to 5000/hr.
# Exit: 0 all paths good, 1 a path is broken, 2 misuse//unreachable API.

set -euo pipefail

REPO="attevon-llc/OpenTranscribe"

# The oldest release `--version vX.Y.Z` is supported for, and WHY it is not simply "all".
#
# v0.1.0-v0.2.1 shipped before nginx/site.conf.template and scripts/ops/generate-ssl-cert.sh
# existed, and both are non-optional in release-manifest.txt because the nginx/HTTPS
# deployment genuinely cannot run without them. The alternative -- marking them optional
# so old tags pass -- would stop the gate noticing if a CURRENT release lost them, which
# is the failure that actually matters. So the floor is declared, not papered over.
#
# Those releases were already 100% uninstallable before the #683 fix (they 404ed one step
# earlier, on the manifest itself), so nothing regressed here. Raise this only when a
# release genuinely drops out of support; never lower it to silence a red run.
MIN_SUPPORTED_RELEASE="v0.3.0"

# The first release published with signed release metadata (docs/design/update_signing_plan.md). The
# installer verifies a release at or above it and refuses to install it unsigned; older releases carry
# no signature and are installed with the documented override, so this gate keeps covering them.
FIRST_SIGNED_RELEASE="v0.7.0"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
INSTALLER="$ROOT/setup-opentranscribe.sh"
MANAGER="$ROOT/opentranscribe.sh"

RED=$'\033[0;31m'
GREEN=$'\033[0;32m'
YELLOW=$'\033[1;33m'
BLUE=$'\033[0;34m'
NC=$'\033[0m'

FAILURES=0
CHECKS=0
# true when checking only the newest release, exactly as the default one-liner installs it.
LATEST_MODE=false

UNSUPPORTED=0
# Set per-release: a failure below MIN_SUPPORTED_RELEASE is reported, but is not a gate
# failure. It must still be PRINTED -- an unsupported release that silently vanished from
# the output would be indistinguishable from one that passed.
LENIENT=false

check_pass() {
    CHECKS=$((CHECKS + 1))
    echo "    ${GREEN}✓${NC} $1"
}
check_note() { echo "    ${BLUE}·${NC} $1"; }
check_fail() {
    CHECKS=$((CHECKS + 1))
    if [[ "$LENIENT" == true ]]; then
        UNSUPPORTED=$((UNSUPPORTED + 1))
        echo "    ${YELLOW}○${NC} $1 ${YELLOW}(below the v${MIN_SUPPORTED_RELEASE#v} support floor — not a gate failure)${NC}"
    else
        FAILURES=$((FAILURES + 1))
        echo "    ${RED}✗${NC} $1"
    fi
}

# True when $1 predates signed releases.
is_unsigned_release() {
    local oldest
    oldest=$(sort -V <<<"${1#v}"$'\n'"${FIRST_SIGNED_RELEASE#v}" | sed -n 1p)
    [[ "$oldest" == "${1#v}" && "${1#v}" != "${FIRST_SIGNED_RELEASE#v}" ]]
}

# True when $1 is older than MIN_SUPPORTED_RELEASE.
is_unsupported() {
    local oldest
    oldest=$(sort -V <<<"${1#v}"$'\n'"${MIN_SUPPORTED_RELEASE#v}" | sed -n 1p)
    [[ "$oldest" == "${1#v}" && "${1#v}" != "${MIN_SUPPORTED_RELEASE#v}" ]]
}

# Retries, because a single transient API call must never fail a release gate. Observed
# 2026-09-06: this gate failed on PR #799 and passed on a re-run of the SAME job with no
# code change, because the release lookup came back empty and Path 4 reported that empty
# string as a verdict. A gate that cries wolf is worse than no gate -- the next time it is
# correctly reporting a broken install path, the reflex is "it's flaky, re-run", and that
# is exactly how the 22-day install outage in #683 would ship again.
gh_api() {
    local url="$1" attempt rc=0
    for attempt in 1 2 3; do
        rc=0
        if [[ -n "${GITHUB_TOKEN:-}" ]]; then
            curl -fsSL --connect-timeout 10 --max-time 30 \
                -H "Authorization: Bearer ${GITHUB_TOKEN}" "$url" && return 0 || rc=$?
        else
            curl -fsSL --connect-timeout 10 --max-time 30 "$url" && return 0 || rc=$?
        fi
        [[ $attempt -lt 3 ]] && sleep $((attempt * 3))
    done
    return "$rc"
}

# Pull one shell function out of a script so it can be run in isolation. Same approach as
# backend/tests/unit/tooling/test_release_manifest.py::_extract_function -- deliberately, so the
# shell gate and the pytest gate exercise identical text.
# Two definition shapes exist and both must be extractable. opentranscribe.sh ships
# standalone, so read_env_value/resolve_default_branch are defined INSIDE an
# `if ! declare -F <name>; then ... fi` guard (common.sh's copy wins when present) --
# i.e. indented, and invisible to a `^name()` match. Extracting the whole guard block
# yields valid bash either way.
extract_fn() {
    local script="$1" name="$2" out
    out=$(sed -n "/^${name}()/,/^}/p" "$script")
    if [[ -z "$out" ]]; then
        out=$(sed -n "/^if ! declare -F ${name}\b/,/^fi$/p" "$script")
    fi
    printf '%s\n' "$out"
}

# Assert every function the checks below run actually exists, BEFORE running any of them.
#
# extract_fn is always called inside $(...), so an `exit` there would only kill the
# subshell: the harness would be built with an empty body and die with a bare 127, which
# reads like a broken test rather than a deleted invariant. Measured -- against a pre-fix
# tree this gate exited 127 with no usable message. Fail here instead, with the name.
require_functions() {
    local missing=() script name
    for spec in "$INSTALLER:resolve_install_ref" \
        "$INSTALLER:resolve_default_branch" \
        "$INSTALLER:download_release_manifest_artifacts" \
        "$INSTALLER:fetch_release_manifest" \
        "$INSTALLER:download_manifest_artifact" \
        "$MANAGER:read_env_value" \
        "$MANAGER:resolve_default_branch" \
        "$MANAGER:resolve_latest_release" \
        "$MANAGER:deployment_ref" \
        "$MANAGER:raw_url_for" \
        "$MANAGER:resolve_config_ref"; do
        script="${spec%%:*}"
        name="${spec##*:}"
        [[ -n "$(extract_fn "$script" "$name")" ]] || missing+=("$(basename "$script")::${name}()")
    done

    [[ ${#missing[@]} -eq 0 ]] && return 0

    echo "${RED}❌ Required function(s) missing — the install-path invariant is gone:${NC}" >&2
    printf '     %s\n' "${missing[@]}" >&2
    echo "   These are what make a pinned install resolvable (issue #683)." >&2
    echo "   Restore them, or update this gate deliberately if the design changed." >&2
    exit 1
}

# ---------------------------------------------------------------------------------------
# Path 1 — a FRESH INSTALL at $tag (`curl … | bash`, with or without --version)
#
# Runs the installer's real download loop. Then checks the thing the 404 hid: that the
# files on disk are the TAG's bytes, not the default branch's. A manifest fallback that
# quietly pulled artifacts from the tip would "pass" an existence check while shipping an
# unpinned install -- the exact bug pinning exists to prevent.
# ---------------------------------------------------------------------------------------
check_fresh_install() {
    local tag="$1" workdir log
    workdir=$(mktemp -d)
    log=$(mktemp)

    if ! (
        cd "$workdir"
        # A signed release gets no override: its signature must verify against the keyring embedded in
        # the installer. Older releases carry no signature and are checked with the override scoped to
        # that one tag, EXCEPT in the default (latest) mode: that is the real one-liner, which has no
        # override, so an unsigned `latest` must fail here and keep the merge to the default branch red
        # until the signed release is published.
        if is_unsigned_release "$tag" && [[ "$LATEST_MODE" != true ]]; then
            export OPENTRANSCRIBE_ALLOW_UNSIGNED="$tag"
        fi
        # shellcheck disable=SC2016  # the harness is built as text on purpose
        bash -c "
            set -uo pipefail
            RED=''; GREEN=''; YELLOW=''; BLUE=''; NC=''
            $(sed -n '/^# --- BEGIN release-verify/,/^# --- END release-verify ---$/p' "$INSTALLER")
            $(extract_fn "$INSTALLER" resolve_default_branch)
            $(extract_fn "$INSTALLER" fetch_release_manifest)
            $(extract_fn "$INSTALLER" download_manifest_artifact)
            $(extract_fn "$INSTALLER" download_release_manifest_artifacts)
            OPENTRANSCRIBE_BRANCH='$tag' download_release_manifest_artifacts
        "
    ) >"$log" 2>&1; then
        check_fail "fresh install at ${tag}: the download loop failed"
        if [[ "$LATEST_MODE" == true ]] && is_unsigned_release "$tag"; then
            check_note "${tag} is the latest release and carries no signed metadata, so the signature-verifying"
            check_note "installer cannot install it. Publish the signed release (finish) before merging it."
        fi
        sed 's/^/        /' "$log" | tail -15
        rm -rf "$workdir" "$log"
        return
    fi
    check_pass "fresh install at ${tag}: all required artifacts downloaded"
    if ! is_unsigned_release "$tag"; then
        if grep -q "signature verified" "$log"; then
            check_pass "fresh install at ${tag}: the release signature verified"
        else
            check_fail "fresh install at ${tag}: installed without a verified signature"
        fi
    fi

    # issue #723: when the manifest had to be borrowed from the default branch (this tag
    # predates release-manifest.txt), a REQUIRED entry the borrowed manifest lists but $tag
    # never shipped (e.g. NOTICE) is expected to be missing, and download_release_manifest_
    # artifacts() now skips it instead of failing the install. Demanding it here would fail
    # a gate the installer itself considers a pass, and is exactly the class of bug #723
    # found: a REQUIRED addition to today's manifest retroactively breaking every already
    # published release's install.
    local manifest_borrowed=false
    if grep -q "predates release-manifest.txt" "$log"; then
        manifest_borrowed=true
        check_note "used the fallback manifest (this release predates release-manifest.txt)"
    fi

    # Every non-optional manifest entry must be on disk -- unless the manifest itself was
    # borrowed from a newer ref, in which case a missing entry means "this tag predates the
    # file", not a broken install.
    local missing=() path flags
    while IFS= read -r line; do
        case "$line" in '' | '#'*) continue ;; esac
        path=$(printf '%s' "$line" | cut -f1 | tr -d '[:space:]')
        flags=$(printf '%s' "$line" | cut -s -f2)
        [[ -n "$path" ]] || continue
        case ",$flags," in *,optional,*) continue ;; esac
        [[ "$manifest_borrowed" == true ]] && continue
        [[ -f "$workdir/$path" ]] || missing+=("$path")
    done <"$workdir/release-manifest.txt"

    if [[ ${#missing[@]} -eq 0 ]]; then
        check_pass "fresh install at ${tag}: every required manifest path is on disk"
    else
        check_fail "fresh install at ${tag}: required paths absent: ${missing[*]}"
    fi

    # THE pin check: bytes must match the tag, not the tip.
    local drifted=() f tag_sha got_sha
    for f in docker-compose.yml opentranscribe.sh .env.example; do
        [[ -f "$workdir/$f" ]] || continue
        tag_sha=$(git -C "$ROOT" show "${tag}:${f}" 2>/dev/null | sha256sum | cut -d' ' -f1)
        got_sha=$(sha256sum "$workdir/$f" | cut -d' ' -f1)
        [[ -n "$tag_sha" ]] || continue
        [[ "$tag_sha" == "$got_sha" ]] || drifted+=("$f")
    done

    if [[ ${#drifted[@]} -eq 0 ]]; then
        check_pass "fresh install at ${tag}: artifacts are ${tag} content (pin intact)"
    else
        check_fail "fresh install at ${tag}: NOT ${tag} content -- install is unpinned: ${drifted[*]}"
    fi

    rm -rf "$workdir" "$log"
}

# ---------------------------------------------------------------------------------------
# Path 2 — `opentranscribe.sh update-full` on an install pinned to $tag
#
# The failure mode here is silent, not a 404: config from the tip merged onto pinned
# images. So the assertion is on the REF CHOSEN, not on whether a download succeeded.
# ---------------------------------------------------------------------------------------
check_update_full_ref() {
    local tag="$1" workdir got
    workdir=$(mktemp -d)
    printf 'OT_IMAGE_TAG=%s\n' "$tag" >"$workdir/.env"

    got=$(cd "$workdir" && bash -c "
        set -uo pipefail
        RED=''; GREEN=''; YELLOW=''; BLUE=''; NC=''
        $(extract_fn "$MANAGER" read_env_value)
        $(extract_fn "$MANAGER" resolve_default_branch)
        $(extract_fn "$MANAGER" resolve_latest_release)
        $(extract_fn "$MANAGER" deployment_ref)
        $(extract_fn "$MANAGER" resolve_config_ref)
        unset OPENTRANSCRIBE_BRANCH
        resolve_config_ref
    " 2>/dev/null)

    if [[ "$got" == "$tag" ]]; then
        check_pass "update-full on a ${tag} install: takes config from ${tag}"
    else
        check_fail "update-full on a ${tag} install: took config from '${got}' -- config/image mismatch"
    fi
    rm -rf "$workdir"
}

# ---------------------------------------------------------------------------------------
# Path 3 — an UNPINNED install (pre-pinning, OT_IMAGE_TAG unset or 'latest')
#
# Backward compatibility: these installs predate OT_IMAGE_TAG entirely and must keep
# working -- they take the latest published release (the default branch publishes no signed
# list) and must SAY they are unpinned rather than pretending otherwise.
# ---------------------------------------------------------------------------------------
check_unpinned_update_full() {
    local label="$1" env_body="$2" latest="$3" workdir out rc
    workdir=$(mktemp -d)
    printf '%s' "$env_body" >"$workdir/.env"

    set +e
    out=$(cd "$workdir" && bash -c "
        set -uo pipefail
        RED=''; GREEN=''; YELLOW=''; BLUE=''; NC=''
        $(extract_fn "$MANAGER" read_env_value)
        $(extract_fn "$MANAGER" resolve_default_branch)
        $(extract_fn "$MANAGER" resolve_latest_release)
        $(extract_fn "$MANAGER" deployment_ref)
        $(extract_fn "$MANAGER" resolve_config_ref)
        unset OPENTRANSCRIBE_BRANCH
        resolve_config_ref
    " 2>&1)
    rc=$?
    set -e

    if [[ $rc -eq 0 ]] && [[ "$(tail -n 1 <<<"$out")" != "$latest" ]]; then
        check_fail "update-full on ${label}: took config from '$(tail -n 1 <<<"$out")', not the latest release ${latest}"
    elif [[ $rc -eq 0 ]] && grep -q "not pinned to a release" <<<"$out"; then
        check_pass "update-full on ${label}: takes the latest release ${latest} AND warns it is unpinned"
    elif [[ $rc -eq 0 ]]; then
        check_fail "update-full on ${label}: took tip config with NO unpinned warning"
    else
        check_fail "update-full on ${label}: refused outright (rc=${rc}) -- breaks existing installs"
    fi
    rm -rf "$workdir"
}

# ---------------------------------------------------------------------------------------
# Path 4 — the default `curl | bash` resolves to the newest PUBLISHED release
#
# resolve_install_ref() reads the GitHub *Release*, never the newest git tag: a tag
# appears 30-90 min before its images are promoted, and resolving to it would hand new
# users a version whose images do not exist. This asserts that is still what happens.
# ---------------------------------------------------------------------------------------
check_default_install_resolves_latest() {
    local expected="$1" got
    got=$(bash -c "
        set -uo pipefail
        source \"$ROOT/scripts/lib/log.sh\"
        $(extract_fn "$INSTALLER" resolve_install_ref)
        unset OPENTRANSCRIBE_VERSION OPENTRANSCRIBE_BRANCH
        resolve_install_ref >/dev/null 2>&1
        printf '%s|%s\n' \"\$OPENTRANSCRIBE_BRANCH\" \"\$OT_IMAGE_TAG\"
    " 2>/dev/null || true)

    if [[ "$got" == "${expected}|${expected}" ]]; then
        check_pass "default 'curl | bash' resolves to ${expected} and pins images to it"
    elif [[ -z "${got//|/}" ]]; then
        # Empty on BOTH sides means resolve_install_ref exited non-zero rather than
        # resolving something wrong -- in practice, the GitHub API call inside it failed.
        # Report that as what it is. Saying "resolved ''" invites the reader to hunt for a
        # value bug that is not there, and the real finding (a user's install dies when the
        # API blips) gets missed.
        check_fail "default 'curl | bash' could not resolve a release at all — resolve_install_ref exited non-zero (GitHub API unreachable or rate-limited). A real install would fail here too."
    else
        check_fail "default 'curl | bash' resolved '${got}', expected '${expected}|${expected}'"
    fi
}

main() {
    local mode=latest explicit_ref=""
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --all-releases)
                mode=all; shift
                ;;
            --ref)
                explicit_ref="${2:-}"
                mode=one
                [[ -n "$explicit_ref" ]] || {
                    echo "--ref needs a tag" >&2; exit 2
                }
                shift 2
                ;;
            -h | --help)
                sed -n '2,30p' "${BASH_SOURCE[0]}"; exit 0
                ;;
            *)
                echo "unknown argument: $1" >&2; exit 2
                ;;
        esac
    done

    echo "${BLUE}▶ Verifying install/update paths against real published releases${NC}"
    echo "  repo: ${REPO}   scripts: working tree at $(git -C "$ROOT" rev-parse --short HEAD)"
    echo ""

    require_functions

    # `gh_api` is captured to a variable FIRST, then filtered via a HERESTRING (`<<<`),
    # never piped straight into `grep -m1`. `grep -m1` exits the instant it finds its one
    # match (very early in a multi-KB GitHub API response), closing the pipe while the
    # writer is still mid-write; the writer gets SIGPIPE/EPIPE, even though the match
    # `grep` needed was already delivered.
    #
    # A first attempt at this fix used `printf '%s' "$json" | grep -m1 ...`, which moves
    # the SAME bug one level down rather than removing it: scripts/CLAUDE.md's own measured
    # table shows a shell BUILTIN emitting a large in-memory string is not safe either --
    # `printf | head -1` aborted 4/100 at 16 KiB and 100/100 at 60 KiB, and GitHub's
    # `/repos/{repo}` response is comfortably in that range. It failed exactly this way in
    # CI ("line 368: printf: write error: Broken pipe") even though it passed locally
    # against the smaller `/releases/latest` response.
    #
    # `<<<` is not a pipe: bash backs a herestring with a temp file, so there is no live
    # process upstream of `grep` for an early exit to SIGPIPE. This is the only fully safe
    # shape, not merely a smaller one.
    local latest_json latest default_branch_json default_branch
    if ! latest_json=$(gh_api "https://api.github.com/repos/${REPO}/releases/latest"); then
        echo "${RED}✗ Could not reach the GitHub API (rate limited? set GITHUB_TOKEN)${NC}" >&2
        exit 2
    fi
    latest=$(grep -m1 '"tag_name"' <<<"$latest_json" | sed -E 's/.*"(v?[0-9]+\.[0-9]+\.[0-9]+)".*/\1/')
    default_branch_json=$(gh_api "https://api.github.com/repos/${REPO}")
    default_branch=$(grep -m1 '"default_branch"' <<<"$default_branch_json" |
        sed -E 's/.*"default_branch"[^"]*"([^"]+)".*/\1/')

    echo "  latest published release: ${YELLOW}${latest}${NC}"
    echo "  default branch (installer is served from here): ${YELLOW}${default_branch}${NC}"
    echo ""

    [[ "$mode" == latest ]] && LATEST_MODE=true
    local -a targets=()
    case "$mode" in
        latest) targets=("$latest") ;;
        one) targets=("$explicit_ref") ;;
        all)
            mapfile -t targets < <(gh_api "https://api.github.com/repos/${REPO}/releases" |
                grep '"tag_name"' | sed -E 's/.*"(v?[0-9]+\.[0-9]+\.[0-9]+)".*/\1/')
            ;;
    esac

    echo "${BLUE}▶ Path 4: default one-line install${NC}"
    check_default_install_resolves_latest "$latest"
    echo ""

    echo "${BLUE}▶ Path 3: pre-pinning installs (backward compatibility)${NC}"
    check_unpinned_update_full "an install with no OT_IMAGE_TAG" 'FOO=bar
' "$latest"
    check_unpinned_update_full "an install pinned to 'latest'" 'OT_IMAGE_TAG=latest
' "$latest"
    echo ""

    local tag
    for tag in "${targets[@]}"; do
        if is_unsupported "$tag"; then
            LENIENT=true
            echo "${BLUE}▶ Release ${tag}${NC} ${YELLOW}(pre-${MIN_SUPPORTED_RELEASE}, unsupported)${NC}"
        else
            LENIENT=false
            echo "${BLUE}▶ Release ${tag}${NC}"
        fi
        check_fresh_install "$tag"
        check_update_full_ref "$tag"
        echo ""
    done

    echo "─────────────────────────────────────────────────────"
    if [[ $UNSUPPORTED -gt 0 ]]; then
        echo "${YELLOW}○ ${UNSUPPORTED} check(s) failed on releases older than ${MIN_SUPPORTED_RELEASE}${NC}"
        echo "  Those tags predate files release-manifest.txt marks required; they were"
        echo "  uninstallable before this gate existed too. Not counted as failures."
    fi
    if [[ $FAILURES -eq 0 ]]; then
        echo "${GREEN}✅ ${CHECKS} checks run, 0 failures — every supported path installs and updates cleanly${NC}"
        exit 0
    fi
    echo "${RED}❌ ${FAILURES} of ${CHECKS} checks FAILED${NC}"
    echo "   A user running the documented one-liner would hit this. Do not release."
    exit 1
}

main "$@"
