#!/bin/bash
# shellcheck disable=SC2329 # the functions replace sourced ones on purpose as test stubs, and the helpers only they call
# Regression test for issue #681 — "a component that was never scanned must never
# read as a component that was scanned and found clean".
#
# The defect: scripts/build/docker-build-push.sh's run_security_scan collapsed TWO
# different non-zero results from scripts/security/security-scan.sh into one branch —
# "scanned, found tolerable CVEs" and "could not scan at all". With
# FAIL_ON_SECURITY_ISSUES defaulting to false, an unscannable component returned
# 0, its status file was written as 0, and the run ended with
# "All security scans completed successfully!". `docs` was already in that state:
# it was in BUILT_COMPONENTS and had a security-scan.sh arm, but the registry-pull
# dispatch handled only backend and frontend, so the default path scanned it
# against an image it never fetched.
#
# WHY THIS TEST IS SHAPED LIKE THIS
#
# None of these paths can be reached through a real build: that needs Docker Hub
# credentials and multi-gigabyte images, so in practice they would not be tested
# at all. Instead the test SOURCES docker-build-push.sh (which is why that script
# now guards its `main` call with a BASH_SOURCE check) and drives the three
# functions that own the decision directly:
#
#   run_security_scan       — does it distinguish the two failures?
#   evaluate_scan_statuses  — does the collector distinguish them?
#   run_parallel_scans      — can the SUMMARY still claim success?
#
# Two of the cases invoke the real security-scan.sh with a real unknown component
# name; the rest use a throwaway scanner stub with a chosen exit code, so the
# caller's branching is tested independently of the scanner's.
#
# Every case is either a MUST-FIRE (the defect must make it fail) or a
# MUST-STAY-CLEAN (correct behaviour must not be broken by the fix). A gate that
# only ever fails is as useless as one that only ever passes.
#
# No Docker, no network, no images, no built artifacts.

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../../.." && pwd)"
BUILD_SCRIPT="$REPO_ROOT/scripts/build/docker-build-push.sh"

# Every repo file this suite makes an assertion ABOUT — the same declared contract
# scripts/test/selftests/test-publish-platforms.sh carries, read by
# backend/tests/unit/tooling/test_precommit_hook_file_scope.py, which fails if this hook's `files:`
# pattern in .pre-commit-config.yaml does not select every entry (or if this array omits a
# path the script reads). This suite's pattern was already correct when the check was added;
# the declaration exists so it CANNOT silently stop being correct, which is what happened to
# the sibling hook.
SUBJECT_FILES=(
    scripts/build/docker-build-push.sh
    scripts/security/security-scan.sh
    scripts/lib/scan-db.sh
    scripts/lib/scan-grype.sh
    scripts/lib/scan-trivy.sh
    scripts/lib/scan-verdict.sh
    scripts/release/50-scan.sh
    scripts/test/selftests/test-scan-not-a-pass.sh
)
# Must stay ABOVE every echo in this file: the contract is that this mode prints paths and
# nothing else.
[ "${OT_PRINT_SUBJECT_FILES:-}" = "1" ] && {
    printf '%s\n' "${SUBJECT_FILES[@]}"; exit 0
}

TMP_ROOT="$(mktemp -d)"
trap 'rm -rf "$TMP_ROOT"' EXIT

REPORTS_DIR="$TMP_ROOT/reports"
DOCKER_LOG="$TMP_ROOT/docker.log"
: >"$DOCKER_LOG"

# shellcheck source=scripts/lib/selftest.sh
source "$REPO_ROOT/scripts/lib/selftest.sh"

# ⚠️ NEVER write `<producer> | grep -q ...` in an `if` in this file (or its sibling).
#
# These suites run under `set -o pipefail`. `grep -q` exits on the FIRST match and closes the
# pipe; the upstream producer then dies with SIGPIPE, and pipefail reports the whole pipeline
# as FAILED — so a MATCH is read as a non-match and the assertion silently inverts.
#
# It is SIZE-DEPENDENT, which is what makes it dangerous: a producer whose output fits in the
# 64 KB pipe buffer finishes before grep exits and the bug does not appear. Measured here — the
# same idiom worked against a ~100-line release stage and inverted against the 1428-line
# docker-build-push.sh, reporting "the hardcoded --platform linux/amd64 pull is gone" while the
# line was still on line 865. A must-fire case that cannot fire is the exact failure mode these
# suites exist to prevent.
#
# Use `[ "$(<producer> | grep -c ...)" -gt 0 ]`: `grep -c` consumes all input, so nothing is
# ever sent SIGPIPE and the count is honest.

# Run a case function with docker-build-push.sh sourced, in an isolated subshell.
#
# Two stubs, both for things that are NOT under test here and that would
# otherwise reach the outside world: the vulnerability-database refresh (a
# multi-minute network download when trivy/grype are installed) and `docker`
# itself, which is replaced by a logger so the pull dispatch can be asserted on
# without pulling anything. `docker` is a shell function, so it is deliberately
# invisible to security-scan.sh, which runs as a child process.
lib_run() {
    local fn="$1"
    (
        set +u # neither script under test runs with `set -u`
        cd "$REPO_ROOT" || exit 99
        # shellcheck source=/dev/null
        . "$BUILD_SCRIPT"
        update_security_tools() { print_info "[stub] vulnerability DB update skipped"; }
        docker() {
            echo "docker $*" >>"$DOCKER_LOG"; return 0
        }
        "$fn"
    )
}

# Write a throwaway scripts/security/security-scan.sh that exits with a chosen code, and
# echo the sandbox directory. run_security_scan resolves the scanner relative to
# cwd, so a case can cd here to control exactly what the scanner reports.
make_scanner_sandbox() {
    local name="$1" exit_code="$2"
    local sandbox="$TMP_ROOT/$name"
    rm -rf "$sandbox"
    mkdir -p "$sandbox/scripts/security"
    printf '#!/bin/bash\nexit %s\n' "$exit_code" >"$sandbox/scripts/security/security-scan.sh"
    chmod +x "$sandbox/scripts/security/security-scan.sh"
    echo "$sandbox"
}

echo "== security-scan.sh: exit codes distinguish 'found something' from 'never looked' =="

# MUST-FIRE. Before the fix this exited 1 — the same code as "scanned, has
# findings" — which is what made the two indistinguishable to every caller.
rc=0
(cd "$REPO_ROOT" && OUTPUT_DIR="$REPORTS_DIR" ./scripts/security/security-scan.sh bogus) \
    >"$TMP_ROOT/scan-bogus.out" 2>&1 || rc=$?
if [ "$rc" -eq 2 ]; then
    ok "an unknown component exits 2 (could not scan), not 1 (findings)"
else
    bad "an unknown component exited $rc; expected 2 (could not scan)"
fi

# MUST-STAY-CLEAN: the machine-readable component contract other scripts derive
# their lists from must actually list the published images (issue #680 added
# `lite`; v0.8.0 added the engine image and one engine image per capability).
known="$( (cd "$REPO_ROOT" && OUTPUT_DIR="$REPORTS_DIR" ./scripts/security/security-scan.sh list-components 2>/dev/null) | tr '\n' ' ')"
if [ "$known" = "backend docs engine engine-lite engine-rtx40 engine-rtx50 engine-sm75 engine-sm90 frontend lite " ]; then
    ok "list-components reports the published components: ${known% }"
else
    bad "list-components reported '${known:0:200}'; expected 'backend docs engine engine-lite engine-rtx40 engine-rtx50 engine-sm75 engine-sm90 frontend lite '"
fi

echo "== parallel trivy scans never share a cache dir (\"cache may be in use\") =="

# MUST-FIRE: each private cache is its own directory holding the pinned DB; with no pinned DB
# there is no cache to scan on (COULD NOT SCAN, never a download in the middle of a scan).
cache_case() (
    # shellcheck source=scripts/lib/scan-db.sh
    source "$REPO_ROOT/scripts/lib/scan-db.sh"
    export TRIVY_CACHE_DIR="$TMP_ROOT/trivy-base"
    mkdir -p "$TRIVY_CACHE_DIR"
    trivy_private_cache >/dev/null && return 1 # no DB yet
    mkdir -p "$TRIVY_CACHE_DIR/db" && echo db >"$TRIVY_CACHE_DIR/db/trivy.db"
    a="$(trivy_private_cache)" && b="$(trivy_private_cache)" || return 2
    [ "$a" != "$b" ] && [ -f "$a/db/trivy.db" ] && [ -f "$b/db/trivy.db" ] || return 3
)
rc=0
cache_case || rc=$?
if [ "$rc" -eq 0 ]; then
    ok "each scan gets its own cache dir with the pinned DB; none without a DB"
else
    bad "trivy_private_cache contract broken (case rc=$rc)"
fi

# MUST-FIRE (R-1): the layer cache of a (component, trivy version) key survives a scan and is
# reused by the next, a new trivy version or component gets its own dir, a re-pinned DB replaces
# the linked one, and a key whose lock is held falls back to a throwaway dir (never a shared one).
keyed_cache_case() (
    # shellcheck source=scripts/lib/scan-db.sh
    source "$REPO_ROOT/scripts/lib/scan-db.sh"
    # shellcheck source=scripts/lib/scan-trivy.sh
    source "$REPO_ROOT/scripts/lib/scan-trivy.sh"
    export TRIVY_CACHE_DIR="$TMP_ROOT/trivy-keyed"
    mkdir -p "$TRIVY_CACHE_DIR/db" && echo db1 >"$TRIVY_CACHE_DIR/db/trivy.db"
    TRIVY_VER="0.60.0"
    trivy() {
        [ "$1" = --version ] && echo "Version: $TRIVY_VER"; return 0
    }
    local k1 k2 k3 a b
    k1="$(trivy_cache_key backend)"
    [ "$k1" = "backend-0.60.0" ] || return 1
    a="$(trivy_keyed_cache "$k1")" || return 2
    mkdir -p "$a/fanal" && echo layer >"$a/fanal/fanal.db"
    echo db2 >"$TRIVY_CACHE_DIR/db/trivy.db.new" && mv "$TRIVY_CACHE_DIR/db/trivy.db.new" "$TRIVY_CACHE_DIR/db/trivy.db"
    b="$(trivy_keyed_cache "$k1")" || return 3
    [ "$a" = "$b" ] && [ -f "$b/fanal/fanal.db" ] || return 4 # same dir, layers kept
    [ "$(cat "$b/db/trivy.db")" = db2 ] || return 5           # the re-pinned DB is the one linked
    k2="$(trivy_cache_key frontend)"
    TRIVY_VER="0.61.0"
    k3="$(trivy_cache_key backend)"
    [ "$k1" != "$k2" ] && [ "$k1" != "$k3" ] || return 6
    # Held lock: scan_trivy must not scan on the held dir.
    exec 8>"$a.lock"
    flock -n 8 || return 7
    TRIVY_VER="0.60.0"
    local seen=""
    scan_trivy_in_cache() {
        seen="$TRIVY_CACHE_DIR"; return 0
    }
    scan_trivy img backend
    [ -n "$seen" ] && [ "$seen" != "$a" ] || return 8
    [ ! -d "$seen" ] || return 9 # the throwaway dir is removed
    exec 8>&-
    scan_trivy img backend
    [ "$seen" = "$a" ] && [ -f "$a/fanal/fanal.db" ] || return 10 # kept after the scan
)
rc=0
keyed_cache_case || rc=$?
if [ "$rc" -eq 0 ]; then
    ok "a keyed trivy cache keeps its layers between scans; held lock falls back to a throwaway dir"
else
    bad "trivy_keyed_cache contract broken (case rc=$rc)"
fi

echo "== run_security_scan: the policy flag tolerates findings, never the absence of a scan =="

# MUST-FIRE. This is the defect itself: FAIL_ON_SECURITY_ISSUES=false (the
# default) used to turn "this component cannot be scanned" into a return of 0.
case_unscannable_component_is_fatal() {
    export FAIL_ON_SECURITY_ISSUES=false
    export SKIP_SECURITY_SCAN=false
    local rc=0
    OUTPUT_DIR="$REPORTS_DIR" run_security_scan bogus >"$TMP_ROOT/rss-bogus.out" 2>&1 || rc=$?
    return "$rc"
}
rc=0
lib_run case_unscannable_component_is_fatal || rc=$?
if [ "$rc" -eq 2 ]; then
    ok "an unscannable component is fatal even with FAIL_ON_SECURITY_ISSUES=false (rc=$rc)"
else
    bad "an unscannable component returned $rc with FAIL_ON_SECURITY_ISSUES=false; expected 2"
fi

# MUST-FIRE, scanner-independent: a scanner exit of 2 must not be readable as a
# finding regardless of what the real security-scan.sh does.
case_scanner_exit_2_is_fatal() {
    local sandbox
    sandbox="$(make_scanner_sandbox sandbox-cannot-scan 2)"
    cd "$sandbox" || return 99
    export FAIL_ON_SECURITY_ISSUES=false
    export SKIP_SECURITY_SCAN=false
    local rc=0
    run_security_scan backend >/dev/null 2>&1 || rc=$?
    return "$rc"
}
rc=0
lib_run case_scanner_exit_2_is_fatal || rc=$?
if [ "$rc" -eq 2 ]; then
    ok "a scanner exit of 2 stays fatal under FAIL_ON_SECURITY_ISSUES=false (rc=$rc)"
else
    bad "a scanner exit of 2 returned $rc under FAIL_ON_SECURITY_ISSUES=false; expected 2"
fi

# MUST-STAY-CLEAN: tolerating FINDINGS is a legitimate policy choice and the fix
# must not have taken it away.
case_findings_still_tolerated() {
    local sandbox
    sandbox="$(make_scanner_sandbox sandbox-findings 1)"
    cd "$sandbox" || return 99
    export FAIL_ON_SECURITY_ISSUES=false
    export SKIP_SECURITY_SCAN=false
    local rc=0
    run_security_scan backend >/dev/null 2>&1 || rc=$?
    return "$rc"
}
rc=0
lib_run case_findings_still_tolerated || rc=$?
if [ "$rc" -eq 0 ]; then
    ok "findings are still tolerated when FAIL_ON_SECURITY_ISSUES=false"
else
    bad "findings returned $rc under FAIL_ON_SECURITY_ISSUES=false; expected 0"
fi

# MUST-STAY-CLEAN: ...and still refused when the operator asks for that.
case_findings_refused_when_asked() {
    local sandbox
    sandbox="$(make_scanner_sandbox sandbox-findings-strict 1)"
    cd "$sandbox" || return 99
    export FAIL_ON_SECURITY_ISSUES=true
    export SKIP_SECURITY_SCAN=false
    local rc=0
    run_security_scan backend >/dev/null 2>&1 || rc=$?
    return "$rc"
}
rc=0
lib_run case_findings_refused_when_asked || rc=$?
if [ "$rc" -eq 1 ]; then
    ok "findings are refused when FAIL_ON_SECURITY_ISSUES=true"
else
    bad "findings returned $rc under FAIL_ON_SECURITY_ISSUES=true; expected 1"
fi

echo "== evaluate_scan_statuses: three outcomes, not two =="

make_status_dir() {
    local name="$1"
    local dir="$TMP_ROOT/$name"
    rm -rf "$dir"
    mkdir -p "$dir"
    echo "$dir"
}

# MUST-STAY-CLEAN
case_eval_all_clean() {
    local d
    d="$(make_status_dir st-clean)"
    echo 0 >"$d/backend.status"
    echo 0 >"$d/docs.status"
    local rc=0
    evaluate_scan_statuses "$d" backend docs >/dev/null 2>&1 || rc=$?
    return "$rc"
}
rc=0
lib_run case_eval_all_clean || rc=$?
if [ "$rc" -eq 0 ]; then
    ok "all-clean statuses evaluate to 0"
else
    bad "all-clean statuses evaluated to $rc; expected 0"
fi

# MUST-FIRE
case_eval_findings() {
    local d
    d="$(make_status_dir st-findings)"
    echo 0 >"$d/backend.status"
    echo 1 >"$d/docs.status"
    local rc=0
    evaluate_scan_statuses "$d" backend docs >/dev/null 2>&1 || rc=$?
    return "$rc"
}
rc=0
lib_run case_eval_findings || rc=$?
if [ "$rc" -eq 1 ]; then
    ok "a findings status evaluates to 1 (scanned, has findings)"
else
    bad "a findings status evaluated to $rc; expected 1"
fi

# MUST-FIRE — the missing-file arm. This is the case that costs nothing to hit
# in production (a subshell killed before it writes) and that previously left
# all_passed untouched, i.e. scored as a pass.
case_eval_missing_status() {
    local d
    d="$(make_status_dir st-missing)"
    echo 0 >"$d/backend.status"
    # docs.status deliberately absent
    local rc=0
    evaluate_scan_statuses "$d" backend docs >/dev/null 2>&1 || rc=$?
    return "$rc"
}
rc=0
lib_run case_eval_missing_status || rc=$?
if [ "$rc" -eq 2 ]; then
    ok "a MISSING status file evaluates to 'not scanned' (rc=$rc)"
else
    bad "a missing status file evaluated to $rc; expected 2"
fi

# MUST-FIRE
case_eval_could_not_scan_status() {
    local d
    d="$(make_status_dir st-cannot)"
    echo 0 >"$d/backend.status"
    echo 2 >"$d/docs.status"
    local rc=0
    evaluate_scan_statuses "$d" backend docs >/dev/null 2>&1 || rc=$?
    return "$rc"
}
rc=0
lib_run case_eval_could_not_scan_status || rc=$?
if [ "$rc" -eq 2 ]; then
    ok "a could-not-scan status evaluates to 'not scanned' (rc=$rc)"
else
    bad "a could-not-scan status evaluated to $rc; expected 2"
fi

echo "== run_parallel_scans: the summary cannot claim success for an unscanned component =="

SUCCESS_BANNER="All security scans completed successfully!"

# MUST-FIRE. The headline symptom of #681, end to end.
case_parallel_unscannable_component() {
    export SKIP_SECURITY_SCAN=false
    export FAIL_ON_SECURITY_ISSUES=false
    local rc=0
    run_parallel_scans bogus >"$TMP_ROOT/parallel-bogus.out" 2>&1 || rc=$?
    return "$rc"
}
rc=0
lib_run case_parallel_unscannable_component || rc=$?
if [ "$rc" -ne 0 ]; then
    ok "run_parallel_scans fails for a component that cannot be scanned (rc=$rc)"
else
    bad "run_parallel_scans returned 0 for a component that cannot be scanned"
fi
if grep -qF "$SUCCESS_BANNER" "$TMP_ROOT/parallel-bogus.out"; then
    bad "the summary printed '$SUCCESS_BANNER' for a component that was never scanned"
else
    ok "the summary does NOT claim success for a component that was never scanned"
fi

# The second, independent gap in the same function (#681): the registry-pull dispatch handled
# only backend and frontend, so docs was scanned against an image that was never fetched.
#
# ⚠️ The MECHANISM moved in #667 and this case moved with it. `run_parallel_scans` no longer
# pulls at all: a single `docker pull --platform linux/amd64 repo:latest` cannot serve a
# multi-arch component, because one local tag holds ONE image — priming it with amd64 is what
# made every leg get scanned as amd64. Fetching is now per-architecture inside
# security-scan.sh's resolve_platform_image, which also VERIFIES what it got.
#
# The guarantee being asserted is unchanged and is what matters: an image is never scanned
# without first being fetched and confirmed. Only the place that enforces it changed, so the
# assertion follows it there rather than being deleted.
case_docs_still_validated_by_parallel_scans() {
    : >"$DOCKER_LOG"
    export SKIP_SECURITY_SCAN=false
    run_security_scan() { return 0; } # not what this case is about
    local rc=0
    run_parallel_scans docs >"$TMP_ROOT/parallel-docs.out" 2>&1 || rc=$?
    return "$rc"
}
rc=0
lib_run case_docs_still_validated_by_parallel_scans || rc=$?
if [ "$rc" -eq 0 ]; then
    ok "docs is accepted by the registry dispatch (a known component is not refused)"
else
    bad "docs was refused by run_parallel_scans (rc=$rc) — a published component cannot be scanned"
fi

# MUST-FIRE: and the fetch-then-verify guarantee really lives in the resolver now. A repo that
# cannot be resolved at all must return non-zero rather than handing back a name to scan.
case_resolver_refuses_unfetchable() {
    local rc=0
    resolve_platform_image ot667nosuchrepo nosuchtag linux/amd64 >/dev/null 2>&1 || rc=$?
    return "$rc"
}
rc=0
(
    set +e
    # shellcheck disable=SC1091 # the real script under test; its main() is guarded by BASH_SOURCE
    . "$REPO_ROOT/scripts/security/security-scan.sh" >/dev/null 2>&1
    set +e
    case_resolver_refuses_unfetchable
) || rc=$?
if [ "$rc" -ne 0 ]; then
    ok "the resolver refuses an image it cannot fetch, rather than naming one to scan"
else
    bad "the resolver returned success for an unfetchable image — it would be scanned against nothing"
fi

# MUST-FIRE — defence in depth: even if the up-front component validation is
# bypassed, the pull dispatch itself must refuse an unknown component rather
# than silently skipping the pull.
case_pull_dispatch_refuses_unknown() {
    : >"$DOCKER_LOG"
    export SKIP_SECURITY_SCAN=false
    assert_components_scannable() { return 0; } # bypass the earlier guard
    run_security_scan() { return 0; }
    local rc=0
    run_parallel_scans bogus >"$TMP_ROOT/parallel-nopull.out" 2>&1 || rc=$?
    return "$rc"
}
rc=0
lib_run case_pull_dispatch_refuses_unknown || rc=$?
if [ "$rc" -ne 0 ] && grep -q 'No registry-pull rule' "$TMP_ROOT/parallel-nopull.out"; then
    ok "the registry-pull dispatch refuses a component it has no rule for"
else
    bad "the pull dispatch silently skipped an unknown component (rc=$rc)"
fi

# MUST-STAY-CLEAN: a genuinely clean run still reports success. Without this the
# suite could be satisfied by a summary that never says anything good.
case_parallel_all_clean_reports_success() {
    : >"$DOCKER_LOG"
    export SKIP_SECURITY_SCAN=false
    run_security_scan() { return 0; }
    local rc=0
    run_parallel_scans backend frontend docs >"$TMP_ROOT/parallel-clean.out" 2>&1 || rc=$?
    return "$rc"
}
rc=0
lib_run case_parallel_all_clean_reports_success || rc=$?
if [ "$rc" -eq 0 ] && grep -qF "$SUCCESS_BANNER" "$TMP_ROOT/parallel-clean.out"; then
    ok "a genuinely clean run still reports success"
else
    bad "a clean run did not report success (rc=$rc)"
fi

echo "== security-scan.sh 'all': one unscannable component poisons the whole verdict =="

# The `all` target is what the release scan gate (scripts/release/50-scan.sh)
# runs. Its aggregation used to be `backend_exit + frontend_exit + docs_exit` —
# a SUM, which cannot express three outcomes, and which the old flat
# `exit 0 / exit 1` ending then flattened again. Measured against the
# pre-fix code: the unscannable case below exits 1, indistinguishable from
# findings. The clean and findings cases already behaved correctly and are here
# as regression guards on the restructure, not as evidence of the bug.
# All of them use stubbed scanners; doing it for real needs the three published
# multi-gigabyte images.
#
# $1 = per-component exit code, as "component:code" pairs; anything unlisted is 0.
scan_all_with() {
    local spec="$1" out="$2"
    (
        set +u
        cd "$REPO_ROOT" || exit 99
        export OUTPUT_DIR="$TMP_ROOT/all-reports"
        # shellcheck source=/dev/null
        . "$REPO_ROOT/scripts/security/security-scan.sh" all
        install_trivy() { :; }
        install_grype() { :; }
        install_syft() { :; }
        install_hadolint() { :; }
        check_dockle() { :; }
        generate_summary() { :; }
        scan_component() {
            local want
            for want in ${spec}; do
                if [ "${want%%:*}" = "$1" ]; then
                    return "${want##*:}"
                fi
            done
            return 0
        }
        main
    ) >"$out" 2>&1
}

rc=0
scan_all_with "" "$TMP_ROOT/all-clean.out" || rc=$?
if [ "$rc" -eq 0 ]; then
    ok "'all' with every component clean exits 0"
else
    bad "'all' with every component clean exited $rc; expected 0"
fi

rc=0
scan_all_with "backend:1 frontend:1" "$TMP_ROOT/all-findings.out" || rc=$?
if [ "$rc" -eq 1 ]; then
    ok "'all' with findings in two components exits 1, not 2 (no summing)"
else
    bad "'all' with findings in two components exited $rc; expected 1"
fi

rc=0
scan_all_with "docs:2" "$TMP_ROOT/all-cannot.out" || rc=$?
if [ "$rc" -eq 2 ]; then
    ok "'all' with one unscannable component exits 2 (could not scan)"
else
    bad "'all' with one unscannable component exited $rc; expected 2"
fi

if grep -qF "All security scans passed!" "$TMP_ROOT/all-cannot.out"; then
    bad "'all' claimed the scans passed while one component was never scanned"
else
    ok "'all' does not claim the scans passed when a component was never scanned"
fi

echo "== every published container is scanned on EVERY architecture leg (#667) =="

# The blind spot this closes: the registry-pull path hardcoded `--platform linux/amd64`, so a
# multi-arch component's arm64 leg was never examined and the amd64 report sat beside it looking
# like coverage. `opentranscribe-backend-lite` publishes amd64 AND arm64, and arm64 hosts run
# the lite image exclusively — so the leg that would have shipped unscanned is the ONLY backend
# a whole platform can install.
#
# Everything below is offline: it exercises the derivation and the naming, never a real pull.

# shellcheck disable=SC1091  # the real script under test; main() is BASH_SOURCE-guarded
source "$REPO_ROOT/scripts/security/security-scan.sh" >/dev/null 2>&1
# ⚠️ security-scan.sh runs `set -e` at file scope and sourcing inherits it HERE. Without this,
# the first deliberate non-zero return below kills this harness mid-suite and the run looks
# like a hang rather than a recorded result. (Observed while writing these cases.)
set +e

# MUST-FIRE: the platform set is DERIVED, and a component with no declared platforms is
# COULD NOT SCAN — never "no architectures to scan, therefore fine".
missing_rc=0
# Exported (not a bare assignment) so it is unambiguously visible to the function under test;
# the subshell keeps it from leaking into later cases.
(
    export PLATFORM_SOURCE=/bin/false
    scan_component_all_platforms lite
) >/dev/null 2>&1 || missing_rc=$?
if [ "$missing_rc" -eq 2 ]; then
    ok "an underivable platform list is COULD NOT SCAN (rc=2), not a silent pass"
else
    bad "an underivable platform list exited $missing_rc; expected 2 — a broken platform table would green-light an unscanned release"
fi

# MUST-STAY-CLEAN: the real table yields the real legs. This is the assertion that fails if a
# component's arm64 leg ever silently drops out of the scan set.
lite_plats="$(component_platforms lite | sort | tr '\n' ' ')"
if [ "$lite_plats" = "linux/amd64 linux/arm64 " ]; then
    ok "lite derives BOTH legs from the platform table: ${lite_plats% }"
else
    bad "lite derived '${lite_plats}', expected 'linux/amd64 linux/arm64 ' — an arch fell out of the scan set"
fi

# MUST-STAY-CLEAN: the default platform source resolves from the script's own location, so
# the derivation works from any caller cwd (it once read ./scripts/..., empty outside the root).
cwd_plats="$(cd / && component_platforms lite | sort | tr '\n' ' ')"
if [ "$cwd_plats" = "linux/amd64 linux/arm64 " ]; then
    ok "lite derives its legs from a different working directory"
else
    bad "lite derived '${cwd_plats}' from cwd=/ — the platform source depends on the caller's cwd"
fi

# Every scannable component must derive a non-empty platform set, or it cannot be fully
# scanned. Derived from list-components so a newly added component is covered automatically.
empty_plats=()
for comp in $(scan_components); do
    [ -n "$(component_platforms "$comp")" ] || empty_plats+=("$comp")
done
if [ ${#empty_plats[@]} -eq 0 ]; then
    ok "every scannable component declares at least one platform"
else
    bad "components with no declared platform (cannot be scanned): ${empty_plats[*]}"
fi

# Report naming must be arch-qualified UNCONDITIONALLY. A scheme where the arch appears only
# for multi-arch components is one where a missing leg looks like an ordinary report.
if [ "$(scan_label lite linux/arm64)" = "lite-arm64" ] &&
    [ "$(scan_label backend linux/amd64)" = "backend-amd64" ]; then
    ok "report labels are arch-qualified for both multi-arch and single-arch components"
else
    bad "scan_label is not arch-qualified: got '$(scan_label lite linux/arm64)' / '$(scan_label backend linux/amd64)'"
fi

# MUST-FIRE: two legs of one component must not collide on a filename. If they did, the second
# scan would overwrite the first and one arch's findings would vanish with nothing to notice.
if [ "$(scan_label lite linux/amd64)" != "$(scan_label lite linux/arm64)" ]; then
    ok "the two legs of a component produce DIFFERENT report stems"
else
    bad "both legs of lite produce the same report stem — one would overwrite the other"
fi

# The hardcoded single-platform pull must be gone from the registry path. Comments are stripped
# because the replacement explains the old line by quoting it.
if [ "$(sed 's/#.*//' "$BUILD_SCRIPT" | grep -cE 'docker pull --platform linux/amd64')" -gt 0 ]; then
    bad "docker-build-push.sh still hardcodes 'docker pull --platform linux/amd64' — multi-arch legs would be scanned as amd64"
else
    ok "the hardcoded --platform linux/amd64 registry pull is gone"
fi

# The release scan stage must require a report PER LEG, and a missing one must fail. It
# previously did `[[ -f "$report" ]] || continue`, which is fail-open: no report meant the
# verification silently skipped itself.
if [ "$(sed 's/#.*//' "$REPO_ROOT/scripts/release/50-scan.sh" | grep -cE '\[\[ -f "\$report" \]\] \|\| continue')" -gt 0 ]; then
    bad "50-scan.sh still skips its report check when the report is missing (fail-open)"
else
    ok "50-scan.sh no longer skips its verification on a missing report"
fi
if grep -q 'legs_verified' "$REPO_ROOT/scripts/release/50-scan.sh"; then
    ok "50-scan.sh counts verified legs and refuses a zero-leg 'clean' scan"
else
    bad "50-scan.sh does not count verified legs — a scan covering nothing could pass"
fi

echo "== security-scan.sh: a scanner that failed, or left a stale report, is COULD NOT SCAN =="

# E-6 (issue #795): scan_trivy / scan_grype / generate_sbom run as the left side of `|| rc=$?`,
# where `set -e` is inert. An unchecked scanner failure fell through to read the report the
# PREVIOUS run left behind (or none: `[ "" -gt 0 ]` is false) and returned 0, so an image the
# scanner never examined passed. Each case runs in a subshell of this one, which sourced
# security-scan.sh above (it only runs `main` when executed), and replaces the scanners with
# shell functions that write what the case needs.
SCAN_OUT="$TMP_ROOT/scan-out"

# Run one case in a subshell with a clean report directory.
scan_run() {
    local fn="$1"
    (
        set +u
        rm -rf "$SCAN_OUT" && mkdir -p "$SCAN_OUT"
        cd "$REPO_ROOT" || exit 99
        export OUTPUT_DIR="$SCAN_OUT" FAIL_ON_FIXABLE_HIGH=true
        "$fn" >"$TMP_ROOT/scan-case.out" 2>&1
    )
}
expect_rc() {
    local want="$1" got="$2" what="$3"
    if [ "$got" -eq "$want" ]; then ok "$what (rc=$got)"; else bad "$what: rc=$got, expected $want"; fi
}

trivy_report() { # severity count -> a minimal trivy report with N vulnerabilities of that severity
    jq -n --arg sev "$1" --argjson n "$2" \
        '{SchemaVersion: 2, ArtifactName: "img", Results: [{Vulnerabilities: [range($n) | {Severity: $sev, FixedVersion: "1.2.3"}]}]}'
}
grype_report() {
    jq -n --arg sev "$1" --argjson n "$2" '{matches: [range($n) | {vulnerability: {severity: $sev, fix: {state: "fixed"}}}]}'
}

# MUST-FIRE: trivy fails and a stale CLEAN report from an earlier run is on disk.
case_trivy_fails_over_a_stale_clean_report() {
    trivy_report CRITICAL 0 >"$OUTPUT_DIR/c-trivy.json"
    trivy() { return 1; }
    local rc=0
    scan_trivy img c || rc=$?
    return "$rc"
}
rc=0
scan_run case_trivy_fails_over_a_stale_clean_report || rc=$?
expect_rc 2 "$rc" "a failed trivy over a stale clean report is COULD NOT SCAN"

# MUST-FIRE: trivy exits 0 but wrote nothing.
case_trivy_writes_no_report() {
    trivy() { return 0; }
    local rc=0
    scan_trivy img c || rc=$?
    return "$rc"
}
rc=0
scan_run case_trivy_writes_no_report || rc=$?
expect_rc 2 "$rc" "trivy exiting 0 without a report is COULD NOT SCAN"

# MUST-FIRE: trivy wrote something that is not a trivy report.
case_trivy_writes_garbage() {
    trivy() {
        [ "$1" = image ] && echo '{}' >"$OUTPUT_DIR/c-trivy.json"; return 0
    }
    local rc=0
    scan_trivy img c || rc=$?
    return "$rc"
}
rc=0
scan_run case_trivy_writes_garbage || rc=$?
expect_rc 2 "$rc" "a trivy report of the wrong shape is COULD NOT SCAN"

# MUST-STAY-CLEAN: a real clean report passes, a real CRITICAL still fails with findings.
case_trivy_clean() {
    trivy() {
        [ "$1" = image ] && trivy_report CRITICAL 0 >"$OUTPUT_DIR/c-trivy.json"; return 0
    }
    local rc=0
    scan_trivy img c || rc=$?
    return "$rc"
}
rc=0
scan_run case_trivy_clean || rc=$?
expect_rc 0 "$rc" "a clean trivy report passes"
case_trivy_critical() {
    trivy() {
        [ "$1" = image ] && trivy_report CRITICAL 2 >"$OUTPUT_DIR/c-trivy.json"; return 0
    }
    local rc=0
    scan_trivy img c || rc=$?
    return "$rc"
}
rc=0
scan_run case_trivy_critical || rc=$?
expect_rc 1 "$rc" "a trivy report with CRITICAL findings is findings, not could-not-scan"

# The same three shapes for grype.
case_grype_fails_over_a_stale_clean_report() {
    grype_report Critical 0 >"$OUTPUT_DIR/c-grype.json"
    grype() { return 1; }
    local rc=0
    scan_grype img c "" || rc=$?
    return "$rc"
}
rc=0
scan_run case_grype_fails_over_a_stale_clean_report || rc=$?
expect_rc 2 "$rc" "a failed grype over a stale clean report is COULD NOT SCAN"
case_grype_critical() {
    grype() {
        local a
        for a in "$@"; do [ "$a" = json ] && grype_report Critical 1 >"$OUTPUT_DIR/c-grype.json"; done
        return 0
    }
    local rc=0
    scan_grype img c "" || rc=$?
    return "$rc"
}
rc=0
scan_run case_grype_critical || rc=$?
expect_rc 1 "$rc" "a grype report with Critical findings is findings, not could-not-scan"

# MUST-FIRE: a syft that fails must not name the SBOM an earlier run left behind.
case_syft_fails_over_a_stale_sbom() {
    echo '{}' >"$OUTPUT_DIR/c-sbom.json"
    syft() { return 1; }
    local rc=0 named
    named=$(generate_sbom img c repo tag 2>/dev/null) || rc=$?
    [ -z "$named" ] || return 98
    return "$rc"
}
rc=0
scan_run case_syft_fails_over_a_stale_sbom || rc=$?
expect_rc 2 "$rc" "a failed syft is COULD NOT SCAN and names no SBOM"

# MUST-FIRE at the STAGE level: a stub trivy that exits 1 must make scan_component exit 2, even
# though every other tool reports clean and a stale clean trivy report is on disk.
case_stage_with_a_dead_trivy() {
    docker() { return 0; }
    lint_dockerfile() { return 0; }
    check_dockle() { return 0; }
    run_dockle() { return 0; }
    syft() {
        local a
        for a in "$@"; do
            case "$a" in cyclonedx-json=*) echo '{"metadata":{}}' >"${a#cyclonedx-json=}" ;; esac
        done
        return 0
    }
    grype() {
        local a
        for a in "$@"; do [ "$a" = json ] && grype_report Critical 0 >"$OUTPUT_DIR/frontend-grype.json"; done
        return 0
    }
    trivy() { return 1; }
    trivy_report CRITICAL 0 >"$OUTPUT_DIR/frontend-trivy.json"
    local rc=0
    scan_component frontend || rc=$?
    return "$rc"
}
rc=0
scan_run case_stage_with_a_dead_trivy || rc=$?
expect_rc 2 "$rc" "a dead trivy makes the whole stage COULD NOT SCAN"

echo ""
echo "passed: $ST_PASS   failed: $ST_FAIL"
[ "$ST_FAIL" -eq 0 ]
