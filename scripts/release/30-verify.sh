#!/bin/bash
# Verify — the fast gate. Everything checkable without Docker images or a build.
#
# Safe to run with the live stack up, and fast enough (well under a minute) to
# run repeatedly while preparing a release. Its job is to make the slow stages
# rare: nothing here should ever be discovered at hour three.
#
# Exit: 0 pass · 1 a blocking check failed · 2 this script and
#       release-criteria.yaml disagree about which criteria exist · 3
#       precondition unmet

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
cd "$REPO_ROOT"

VERSION="${1:-${RELEASE_VERSION:-}}"
JSON_OUT="${JSON_OUT:-false}"

# ── Criteria ───────────────────────────────────────────────────────────────
# Severity is NOT decided here: release-criteria.yaml decides whether a failure stops the release
# and this script only decides whether each check passed. criteria-lib.sh holds the contract
# (loads SEVERITY[], `record`, criteria_assert_all_checked).
export STAGE_ID=verify
# shellcheck source=scripts/release/criteria-lib.sh
source "$SCRIPT_DIR/criteria-lib.sh"

echo "Verify ${VERSION:-<version from VERSION file>}" >&2

# Version sources, Alembic single head, Dockerfile build-arg contract, blog slugs
if python3 scripts/release/check-version-consistency.py --mode pre-tag >/dev/null 2>&1; then
    record version-consistency pass
else
    record version-consistency fail "see the checker output" \
        "python3 scripts/release/check-version-consistency.py --mode pre-tag"
fi

# leg_proven <status.tsv> <leg>: true when the tree is clean and the file (a test-matrix or
# ot-pipeline status.tsv) has a `<leg><TAB>PASS<TAB><HEAD>` row. The pipeline passes these files
# (OT_DEPLOYMENTS_PROVEN_BY, OT_AUDIT_PROVEN_BY, OT_DOCS_PROVEN_BY) when legs 1.6, 1.9 and 1.1b
# passed earlier in the same run, so verify does not run those checks a second time; a stale or
# hand-set value only costs the skip, never the check.
leg_proven() {
    local head
    [[ -n "$1" && -f "$1" ]] || return 1
    head="$(git rev-parse HEAD 2>/dev/null)" || return 1
    [[ -z "$(git status --porcelain 2>/dev/null)" ]] || return 1
    awk -F'\t' -v leg="$2" -v c="$head" '$1 == leg && $2 == "PASS" && $3 == c { found = 1 } END { exit !found }' "$1"
}

# Every documented deployment permutation
if leg_proven "${OT_DEPLOYMENTS_PROVEN_BY:-}" 1.6; then
    record deployment-matrix pass "proven by leg 1.6 in ${OT_DEPLOYMENTS_PROVEN_BY}"
elif ./scripts/guards/validate-deployments.sh >/dev/null 2>&1; then
    record deployment-matrix pass
else
    record deployment-matrix fail "a permutation is invalid" "./scripts/guards/validate-deployments.sh"
fi

# Release-artifact manifest: every listed path must exist, or a pinned install
# 404s for every user on that tag.
if [[ -f release-manifest.txt ]]; then
    missing=()
    while IFS= read -r line; do
        case "$line" in '' | '#'*) continue ;; esac
        path="$(printf '%s' "$line" | cut -f1 | tr -d '[:space:]')"
        [[ -n "$path" && ! -e "$path" ]] && missing+=("$path")
    done <release-manifest.txt
    if [[ ${#missing[@]} -eq 0 ]]; then
        record release-manifest pass
    else
        record release-manifest fail "missing: ${missing[*]}" "fix the paths in release-manifest.txt"
    fi
else
    record release-manifest fail "release-manifest.txt not found"
fi

# Signing keyring: a release is signed at `finish`, and an installer that embeds no key (or two copies
# of the verifier that differ) fails every install closed. Caught here, not after the 13.8 GB build.
if keyring_out="$(./scripts/release/signing-keys.sh check 2>&1)"; then
    record signing-keyring-ready pass
else
    record signing-keyring-ready fail "$(printf '%s' "$keyring_out" | tr '\n' ' ')" \
        "./scripts/release/signing-keys.sh generate <dir outside the repo>, then add-public (releasing.md, 'Signing key')"
fi

# Structural gates that need no service
if backend/venv/bin/pytest -o addopts="" -q \
    backend/tests/unit/db/test_alembic_chain.py \
    backend/tests/unit/db/test_model_registration.py \
    backend/tests/unit/tooling/test_release_manifest.py \
    backend/tests/unit/tooling/test_install_upgrade_scripts.py \
    backend/tests/unit/tooling/test_upgrade_rollback.py \
    backend/tests/unit/tooling/test_upgrade_backup_restore_arms.py \
    backend/tests/unit/tooling/test_installer_download.py \
    backend/tests/unit/tooling/test_release_signing_verify.py \
    backend/tests/unit/core/test_env_example_coverage.py >/dev/null 2>&1; then
    record structural-tests pass
else
    record structural-tests fail "alembic chain / models / manifest / install+upgrade scripts / env coverage" \
        "backend/venv/bin/pytest -o addopts='' backend/tests/unit/db/test_alembic_chain.py backend/tests/unit/db/test_model_registration.py backend/tests/unit/tooling/test_release_manifest.py backend/tests/unit/core/test_env_example_coverage.py"
fi

# Docs build — the only thing that catches a duplicate blog slug or an undefined
# author/tag, and deploy-docs.yml does NOT run on tag pushes.
#
# `docs-site/node_modules` is gitignored, so "absent" is the state of EVERY
# fresh checkout and every worktree. Recording that as `warn` meant the check
# this comment calls "the only thing that catches a duplicate blog slug" was
# skipped by default and verify still exited 0 — a pass that measured nothing.
# It is now NOT MEASURED against a blocking criterion, which stops the stage.
# Two ways past it, both deliberate: install the deps, or opt out explicitly
# with SKIP_DOCS_BUILD=true (recorded as an opt-out, still never a pass).
if [[ "${SKIP_DOCS_BUILD:-false}" == "true" ]]; then
    record docs-build not-measured "SKIP_DOCS_BUILD=true — the operator opted out" \
        "unset SKIP_DOCS_BUILD to measure it" waived
elif leg_proven "${OT_DOCS_PROVEN_BY:-}" 1.1b; then
    # Leg 1.1b runs the push-stage docs-build hook (scripts/build/docs-build.sh, the same build).
    record docs-build pass "proven by leg 1.1b (hook docs-build) in ${OT_DOCS_PROVEN_BY}"
elif [[ ! -d docs-site/node_modules ]]; then
    record docs-build not-measured "docs-site/node_modules absent, so the docs were never built" \
        "npm --prefix docs-site ci   (or SKIP_DOCS_BUILD=true to opt out on the record)"
elif (cd docs-site && npm run build >/dev/null 2>&1); then
    record docs-build pass
else
    record docs-build fail "docs-site build failed" "cd docs-site && npm run build"
fi

# Visual baselines vs the UI they describe.
#
# Two git facts, no browser and no stack: has frontend/src moved since the
# committed screenshots were last refreshed? It reports that the EVIDENCE has
# expired, never that the UI regressed — only the e2e suite against an isolated
# seeded stack can say that, and it cannot run here or in CI.
#
# `git log <baseline-commit>..HEAD -- frontend/src` is deliberately a COMMIT
# COUNT rather than a timestamp comparison: commit dates are attacker- and
# rebase-controlled and can run backwards on a merge, whereas reachability
# cannot. A shallow clone has no history to walk, so that is NOT MEASURED
# rather than a silent zero.
VISUAL_BASELINE_DIR="backend/tests/e2e/__screenshots__"
# The UI the baselines picture: frontend/src minus files that render nothing (unit tests, their
# snapshots, mocks and setup), so a test-only commit cannot make the evidence look expired.
# A commit touching a component and its test still counts: the exclusion is per path.
VISUAL_UI_PATHSPEC=(
    frontend/src/
    ':(exclude,glob)frontend/src/**/*.test.ts'
    ':(exclude,glob)frontend/src/**/*.spec.ts'
    ':(exclude,glob)frontend/src/**/__snapshots__/**'
    ':(exclude,glob)frontend/src/**/__mocks__/**'
    ':(exclude,glob)frontend/src/test-mocks/**'
    ':(exclude)frontend/src/test-setup.ts'
)
if [[ "${SKIP_VISUAL_BASELINE_FRESHNESS:-false}" == "true" ]]; then
    record visual-baselines-fresh not-measured \
        "SKIP_VISUAL_BASELINE_FRESHNESS=true — the operator opted out" \
        "unset SKIP_VISUAL_BASELINE_FRESHNESS to measure it" waived
elif [[ "$(git rev-parse --is-shallow-repository 2>/dev/null)" == "true" ]]; then
    record visual-baselines-fresh not-measured \
        "shallow clone — the history needed to compare the two paths is absent" \
        "git fetch --unshallow"
elif [[ ! -d "$VISUAL_BASELINE_DIR" ]]; then
    record visual-baselines-fresh not-measured \
        "$VISUAL_BASELINE_DIR is missing, so there is nothing to compare the UI against" \
        "restore the baselines, or drop this criterion if the suite was removed"
else
    baseline_commit="$(git log -1 --format=%H -- "$VISUAL_BASELINE_DIR" 2>/dev/null || true)"
    if [[ -z "$baseline_commit" ]]; then
        record visual-baselines-fresh not-measured \
            "no commit in history touches $VISUAL_BASELINE_DIR" \
            "commit the baselines so their age is knowable"
    else
        # Count only commits that are ANCESTORS of HEAD, so a stale branch
        # cannot look fresh by having the baselines committed on some other line.
        ui_drift="$(git log --oneline "${baseline_commit}..HEAD" -- "${VISUAL_UI_PATHSPEC[@]}" 2>/dev/null | wc -l | tr -d ' ')"
        if [[ "$ui_drift" -eq 0 ]]; then
            record visual-baselines-fresh pass
        else
            record visual-baselines-fresh fail \
                "frontend/src has ${ui_drift} commit(s) newer than the baselines in $VISUAL_BASELINE_DIR" \
                "./scripts/test/e2e/update-visual-baselines.sh --reason \"<what changed in the UI>\"   (stands up the isolated seeded stack, refuses a library that is not exactly the seed corpus, shows every diff before accepting, and records provenance; review each image)"
        fi
    fi
fi

# Known critical/high advisories in the tree being released. Same script as the PR workflow and
# the weekly scan, so there is one definition of "known advisory": it reads the LOCKED versions of
# this tree (never GitHub's default-branch alerts) and the allowlist with its expiry dates.
# Exit 1 = an advisory blocks, 3 = an audit could not run (needs network, pip-audit or uv, cargo-deny).
if [[ "${SKIP_DEPENDENCY_AUDIT:-false}" == "true" ]]; then
    record dependency-audit-clean not-measured "SKIP_DEPENDENCY_AUDIT=true — the operator opted out" \
        "unset SKIP_DEPENDENCY_AUDIT to measure it" waived
elif [[ -n "${OT_AUDIT_PROVEN_BY:-}" ]] && leg_proven "$OT_AUDIT_PROVEN_BY" 1.9; then
    record dependency-audit-clean pass "proven by leg 1.9 in ${OT_AUDIT_PROVEN_BY}"
else
    audit_rc=0
    audit_out="$("$CRITERIA_PY" scripts/security/dependency-audit.py 2>&1)" || audit_rc=$?
    audit_summary="$(printf '%s' "$audit_out" | grep -E '^(BLOCKING|EXPIRED|COULD NOT RUN|FAIL|NOT MEASURED)' | head -5 | tr '\n' ' ' || true)"
    case "$audit_rc" in
        0) record dependency-audit-clean pass ;;
        1) record dependency-audit-clean fail "$audit_summary" \
            "python3 scripts/security/dependency-audit.py; upgrade forward, or add a reasoned, dated entry to security/dependency-audit-allowlist.yaml" ;;
        *) record dependency-audit-clean not-measured "$audit_summary" \
            "python3 scripts/security/dependency-audit.py (needs network, pip-audit or uv, and cargo-deny), or SKIP_DEPENDENCY_AUDIT=true to opt out on the record" ;;
    esac
fi

# ── The criteria file and this script must agree ───────────────────────────
criteria_assert_all_checked

if [[ "$JSON_OUT" == "true" ]]; then
    joined=$(
        IFS=,
        echo "${RESULTS[*]}"
    )
    next='["proceed to test/build"]'
    [[ $FAIL -gt 0 ]] && next='["fix the failing criteria, then re-run verify"]'
    printf '{"stage":"verify","version":"%s","status":"%s","criteria":[%s],"next":%s}\n' \
        "${VERSION:-unknown}" "$([[ $FAIL -eq 0 ]] && echo pass || echo fail)" "$joined" "$next"
fi

echo >&2
echo "—— $PASS passed, $FAIL failed, $WARN warnings" >&2
[[ $FAIL -eq 0 ]] || exit 1
exit 0
