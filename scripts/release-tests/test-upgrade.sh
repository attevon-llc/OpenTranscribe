#!/bin/bash
# shellcheck disable=SC2329 # each phase function is run by name through `phase NN fn` (lib/scenario.sh), which ShellCheck cannot follow
# Scenario B — in-place upgrade from the previous published release to this one.
#
# What this proves:
#   A real user with real data on the previous release can run the documented
#   upgrade path (`./opentranscribe.sh update` ≈ `compose down/pull/up`) and
#   find their MinIO objects, transcripts, speakers, and search indices intact
#   after the migration chain runs — AND, if the upgrade goes wrong, that the
#   documented recovery path (`opentranscribe.sh backup`/`restore`,
#   `opentranscribe.sh update --rollback`) actually works (issue #598, and issue
#   #613 — backup/restore moved from opentr.sh, which a real production install
#   never has, into opentranscribe.sh, the script it actually ships with).
#
# Phases:
#   00  preflight + secrets gate
#   01  build local $TO_VERSION images (skipped if already present from Scenario A)
#   02  verify Docker Hub has :$FROM_VERSION tags
#   03  create $FROM_VERSION worktree, copy compose into TEST_ROOT, patch
#   04  generate isolated .env, start the $FROM_VERSION stack, wait for health
#   05  register user, upload media via URL, wait for completion
#   06  snapshot pre-upgrade state (postgres SELECTs, MinIO ETags, transcripts)
#   06b take the pre-upgrade backup — the rollback oracle (shipped pg_dump
#       recipe + opentranscribe.sh backup, cross-checked; scratch-restore
#       verified; issue #613 — this is the SHIPPED command now, not opentr.sh)
#   06c stop $FROM_VERSION, copy every named volume for phase 17b's variants, start it again
#   07  down $FROM_VERSION, swap compose to current head, re-patch, point to local images
#   08  './opentranscribe.sh update --version $TO_VERSION' — the real upgrade
#       path, which also records the rollback bookkeeping phase 12 checks
#   09  snapshot post-upgrade state
#   10  diff snapshots, run feature liveness checks, write REPORT.md
#   11  new upload + transcription on the upgraded stack (does it still work?)
#   11b v0.6.0 feature checks (lib/feature-checks.sh); forward path only, before the purge-sensitive tail
#   11c the voiceprint upgrade (when this hop runs v479) reaches complete, names survive (lib/voiceprint-upgrade.sh)
#   12  assert the rollback precondition (# OT_PREVIOUS_IMAGE_TAG) was recorded
#   13  stage the rollback tree (unpinned images); verify the TO-side backup too
#   14  damage the database through the real API (delete a file, rename a speaker)
#   15  restore the phase-06b backup; assert EXACT pre-backup state (content
#       digests, not row counts) — R-1..R-2, R-6..R-13, gated by ROLLBACK_REHEARSAL.
#       Issue #610: restore now leaves the app STOPPED on a schema-head mismatch
#       (R-13 asserts this directly), so R-3/R-4/R-5 — which need a running
#       application to serve the restored data — moved to phase 16.
#   16  './opentranscribe.sh update --rollback'; assert the FROM image serves
#       the restored FROM database through its real API — B-1..B-8, plus
#       R-3/R-4/R-5 (moved from phase 15, issue #610)
#   17  roll forward again — the documented recovery loop, end to end — F-1..F-5
#   17c encrypted (backup --encrypt --passphrase-file) and scheduled (in-app, plain and encrypted)
#       backups restore to the same content digest (lib/backup-checks.sh)
#   18  summary
#
# ROLLBACK_REHEARSAL=0 / --no-rollback skips 13-17 (12 and 18 still run).
# ROLLBACK_INJECT_FAULT=truncate|no-damage|stale-oracle deliberately breaks
# one input of the tail so its own failure detection is exercised for real —
# see selftest-rollback-fault-injection.sh for the fast (~1 min), no-live-stack
# version of that same proof.
#
# Future releases need NO edits: FROM and TO are discovered (see the Tunables
# block). FROM_VERSION / TO_VERSION override a single hop.
#
# MULTI-HOP (issue #783): when FROM_VERSION is unset, lib/versions.sh's
# ver_upgrade_sources() DERIVES a set of sources — the newest Hub-published
# release of each of the last OT_UPGRADE_SOURCE_MINORS (default 2) minor series
# strictly below TO — and this script RE-EXECS itself once per source (a patch
# TO collapses to one hop; see ver_upgrade_sources' own header for why). Each
# hop is a complete, independent run under $RUN_ROOT/from-<version>/, torn down
# before the next one starts; a roll-up REPORT.md + hops.tsv lands at
# $RUN_ROOT (== the top-level TEST_ROOT of the invocation that triggered the
# dispatch). FROM_VERSIONS (plural, space-separated) OVERRIDES the derivation
# with an explicit list — still one hop per entry, still re-exec, no Hub/git
# validation of the list itself (each entry is validated where it is used, one
# hop at a time). `--list-sources` prints the derived (or overridden) list and
# exits, starting nothing.
#
# Exit codes — the contract scripts/release/release.sh and scripts/test/test-matrix.sh share:
#   0 every assertion PASSed (every hop, for a multi-hop dispatch) ·
#   1 an assertion FAILed or a guardrail refused (in any hop) ·
#   2 misuse (unknown argument, --only-rollback without a completed TEST_ROOT,
#     or --only-rollback against a dispatch of more than one source) ·
#   4 operator abort (declined the I UNDERSTAND prompt, in any hop)
# Preconditions that a real operator can clear (live containers up, ports bound, disk
# space) currently exit 1 rather than the contract's 3 — see gr_die in lib/guardrails.sh.
# Multi-hop aggregates across hops with precedence 4 -> 2 -> 3 -> 1 -> 0 (a hop that
# never got to run, because an earlier one aborted or left ports bound, records 3 --
# "never attempted" is a different fact from "ran and failed" and the aggregate must
# not conflate them).

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LIB_DIR="$SCRIPT_DIR/lib"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

# ─── Tunables ───────────────────────────────────────────────────────────────
TEST_SCENARIO="upgrade"
# Label namespace (used for cleanup). The actual COMPOSE_PROJECT_NAME used by
# docker compose stays at its default ('opentranscribe') so this scenario
# exercises stock container, network, and volume names — same as a real user.
# A namespaced run (OT_SCENARIO_NS, lib/scenario-names.sh) is its own label namespace too, so its
# `.last-<name>` record and its cleanup never reach a sibling run of the same scenario.
TEST_PROJECT_NAME="${OT_SCENARIO_NS:-${TEST_PROJECT_NAME:-ot-reltest-upgrade}}"
TEST_ROOT_DEFAULTED=0
[[ -n "${TEST_ROOT:-}" ]] || TEST_ROOT_DEFAULTED=1
# shellcheck source=lib/test-runs-dir.sh
source "$LIB_DIR/test-runs-dir.sh"
TEST_ROOT="${TEST_ROOT:-$OT_TEST_RUNS_DIR/${TEST_PROJECT_NAME}-$(date +%Y%m%d-%H%M%S)}"
TEST_LABEL="com.opentranscribe.release-test=${TEST_SCENARIO}"

# FROM/TO are DISCOVERED, not hardcoded.
#
# The old defaults (v0.3.3 -> 0.4.0) were correct for exactly one release and
# then quietly tested the wrong thing. GitLab deleted their equivalent CI job for
# precisely this reason: it read the previous version from a file that went stale
# and silently validated an upgrade nobody was performing.
#
# TO   = the VERSION file (the release being cut; its tag does not exist yet and
#        its images are not on Hub, so nothing else can name it).
# FROM = when pinned, used as-is (Hub-verified). Otherwise DERIVED by
#        lib/versions.sh's ver_upgrade_sources(): the newest Hub-published
#        release of each of the last OT_UPGRADE_SOURCE_MINORS minor series
#        below TO (default 2 -> {newest patch of TO's predecessor minor,
#        newest patch of the minor before that}; a patch TO collapses to one
#        hop). A tag with no Hub images is not something a user could be
#        running, so it is never a valid upgrade source.
#
# Both remain overridable. FROM_VERSIONS (plural, space-separated) REPLACES the
# derived set outright and runs the scenario once per listed source — set it to
# pin an exact multi-hop set (e.g. for a --list-sources negative test), not to
# "enable" multi-hop, which the derivation already does on its own.
FROM_VERSION="${FROM_VERSION:-}"
FROM_VERSIONS="${FROM_VERSIONS:-}"
LOCAL_IMAGE_TAG="${LOCAL_IMAGE_TAG:-}"
# Set REQUIRE_PREVIOUS=1 to turn "no published previous release" into a failure
# rather than a skip. The release gate sets it; a first-ever release does not.
REQUIRE_PREVIOUS="${REQUIRE_PREVIOUS:-0}"
# How many of the most recent minor series below TO to derive an upgrade source
# from. See lib/versions.sh's ver_upgrade_sources() for the full derivation and
# why 2 (not "previous + oldest", not "previous + previous-minor's .0").
OT_UPGRADE_SOURCE_MINORS="${OT_UPGRADE_SOURCE_MINORS:-2}"
export OT_UPGRADE_SOURCE_MINORS

# GPU policy: default to GPU 1 (RTX 3080 Ti, free on this host).
TEST_USE_GPU="${TEST_USE_GPU:-true}"
TEST_GPU_DEVICE_ID="${TEST_GPU_DEVICE_ID:-1}"
export TEST_USE_GPU TEST_GPU_DEVICE_ID

# Use the one-liner's default ports (5173-5180) since the live deployment is
# stopped and Scenario A's containers will be torn down before this scenario
# starts. The compose project name 'opentranscribe' (the one-liner default)
# isolates this scenario's named volumes from any other run.
TEST_FRONTEND_PORT="${FRONTEND_PORT:-5173}"
TEST_BACKEND_PORT="${BACKEND_PORT:-5174}"
TEST_FLOWER_PORT="${FLOWER_PORT:-5175}"
TEST_POSTGRES_PORT="${POSTGRES_PORT:-5176}"
TEST_REDIS_PORT="${REDIS_PORT:-5177}"
TEST_MINIO_PORT="${MINIO_PORT:-5178}"
TEST_MINIO_CONSOLE_PORT="${MINIO_CONSOLE_PORT:-5179}"
TEST_OPENSEARCH_PORT="${OPENSEARCH_PORT:-5180}"
TEST_PORTS="$TEST_FRONTEND_PORT $TEST_BACKEND_PORT $TEST_FLOWER_PORT $TEST_POSTGRES_PORT $TEST_REDIS_PORT $TEST_MINIO_PORT $TEST_MINIO_CONSOLE_PORT $TEST_OPENSEARCH_PORT"

# Default admin user created by backend on first start (override if changed)
TEST_ADMIN_EMAIL="${TEST_ADMIN_EMAIL:-admin@example.com}"
TEST_ADMIN_PASSWORD="${TEST_ADMIN_PASSWORD:-password}"

# Test media: directory of small real media files (mp3/m4a/wav/mp4) to upload.
TEST_MEDIA_DIR="${TEST_MEDIA_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/opentranscribe/test-media}"
# Upper bound on a single test media file.
#
# This was a hardcoded 5M, which quietly excluded every realistic sample: real
# multi-speaker material is tens of megabytes, so the harness was only ever
# transcribing short single-speaker clips and never exercised diarization on
# anything resembling production input. The cap exists to bound run time, not
# to keep files small for their own sake — so it is a knob, and a generous one.
TEST_MEDIA_MAX_SIZE="${TEST_MEDIA_MAX_SIZE:-100M}"

DO_CLEANUP=0
DO_FORCE=0
ONLY_ROLLBACK=0
LIST_SOURCES=0
# ROLLBACK_REHEARSAL gates phases 13-17 (issue #598): the backup/restore +
# `update --rollback` tail. Defaults ON — it is part of what a release
# rehearsal is now expected to prove — with an explicit opt-out for anyone who
# only wants the forward-upgrade proof phases 00-11 already gave.
ROLLBACK_REHEARSAL="${ROLLBACK_REHEARSAL:-1}"
# ROLLBACK_INJECT_FAULT deliberately breaks one step of the rollback tail so the
# tail's own failure detection is exercised for real rather than assumed — a
# leg that silently asserts nothing looks exactly like a leg that passes.
# Modes: truncate | no-damage | stale-oracle (see phases 14/15). Unset = off.
ROLLBACK_INJECT_FAULT="${ROLLBACK_INJECT_FAULT:-}"

# Captured BEFORE the arg-parsing loop below consumes "$@", so the multi-hop
# dispatcher (issue #783) can re-exec a child with the SAME flags an operator
# passed at the top level -- --force and --no-rollback need to reach every hop,
# not just the first (--yes and ROLLBACK_INJECT_FAULT are env vars, already
# `export`ed below, so every child inherits them regardless).
ORIGINAL_ARGS=("$@")

while (($# > 0)); do
    case "$1" in
        --cleanup) DO_CLEANUP=1 ;;
        --force) DO_FORCE=1 ;;
        --yes) export OT_RELEASE_TEST_YES=1 ;;
        --no-rollback) ROLLBACK_REHEARSAL=0 ;;
        --no-variants) UPGRADE_VARIANTS=0 ;;
        --only-rollback) ONLY_ROLLBACK=1 ;;
        --list-sources) LIST_SOURCES=1 ;;
        --help | -h)
            cat <<EOF
Usage: $0 [--cleanup] [--force] [--yes] [--no-rollback|--only-rollback] [--no-variants] [--list-sources]

Prerequisite: stop the live deployment first with \`./opentr.sh stop\`.
This scenario runs under the one-liner's stock container names and ports so it
exercises what a real user gets; it cannot run alongside the live stack.
After the test, restart it with \`./opentr.sh start dev\` (or whichever
mode you were using).

MULTI-HOP: when FROM_VERSION is unset, FROM is DERIVED as a SET (not a single
value) by lib/versions.sh's ver_upgrade_sources() -- the newest Hub-published
release of each of the last OT_UPGRADE_SOURCE_MINORS minor series below TO --
and this script re-execs itself once per derived source, tearing its own stack
down between hops. FROM_VERSIONS (plural) overrides the derived set outright.
--list-sources prints the set that would be used and exits, starting nothing.

Env:
  TEST_PROJECT_NAME      default ot-reltest-upgrade  (used as label namespace)
  TEST_ROOT              default $OT_TEST_RUNS_DIR/<name>-<ts>
                         (multi-hop: the ROLL-UP root; each hop gets its own
                         TEST_ROOT/from-<version>/ beneath it)
  FROM_VERSION           pins exactly one hop; unset = derive/dispatch (below)
  FROM_VERSIONS          space-separated list; OVERRIDES the derived set and
                         runs the scenario once per listed source
  OT_UPGRADE_SOURCE_MINORS  default 2 -- how many minor series below TO to derive
                         an upgrade source from (see lib/versions.sh)
  TO_VERSION             auto: the VERSION file
  LOCAL_IMAGE_TAG        alias for TO_VERSION (locally built tag for the "after" stack)
  REQUIRE_PREVIOUS       1 = fail instead of skip when no previous release exists
  FRONTEND_PORT..        default 5173-5180 (one-liner defaults; see README)
  ROLLBACK_REHEARSAL     0 = skip phases 13-17 (the backup/restore + rollback tail)
  ROLLBACK_INJECT_FAULT  truncate|no-damage|stale-oracle — self-check, breaks the
                         tail on purpose so its failure detection is exercised
  --no-rollback          same as ROLLBACK_REHEARSAL=0
  --no-variants          skip phase 17b, B-doc and B-legacy (UPGRADE_VARIANTS=0); one SKIP row
  --only-rollback        resume at phase 12, reusing an already-completed
                         TEST_ROOT's phase-00..11 markers (run the full
                         scenario first; this does not fabricate that state).
                         Not valid against a multi-hop dispatch of more than
                         one source -- pin TEST_ROOT and FROM_VERSION to the
                         one hop being resumed instead.
  --list-sources         print the derived (or FROM_VERSIONS-overridden) set of
                         upgrade sources and exit; starts nothing (no docker,
                         no containers -- only Docker Hub manifest lookups)
EOF
            exit 0
            ;;
        *)
            echo "unknown arg: $1" >&2; exit 2
            ;;
    esac
    shift
done

if ((ONLY_ROLLBACK == 1)); then
    ROLLBACK_REHEARSAL=1
    if [[ ! -f "$TEST_ROOT/.phase/11.done" ]]; then
        echo "--only-rollback requires a TEST_ROOT that already completed phase 11." >&2
        echo "Run the full scenario first (or point TEST_ROOT at one that did):" >&2
        echo "  TEST_ROOT=$TEST_ROOT $0" >&2
        exit 2
    fi
fi
export ROLLBACK_REHEARSAL ROLLBACK_INJECT_FAULT

export TEST_SCENARIO TEST_PROJECT_NAME TEST_ROOT TEST_LABEL
export TEST_FRONTEND_PORT TEST_BACKEND_PORT TEST_FLOWER_PORT TEST_POSTGRES_PORT \
    TEST_REDIS_PORT TEST_MINIO_PORT TEST_MINIO_CONSOLE_PORT TEST_OPENSEARCH_PORT \
    TEST_PORTS

# shellcheck source=lib/guardrails.sh
source "$LIB_DIR/guardrails.sh"
# shellcheck source=lib/compose-patch.sh
source "$LIB_DIR/compose-patch.sh"
# shellcheck source=lib/env-template.sh
source "$LIB_DIR/env-template.sh"
# shellcheck source=lib/api-client.sh
source "$LIB_DIR/api-client.sh"
# shellcheck source=lib/assertions.sh
source "$LIB_DIR/assertions.sh"
# shellcheck source=lib/versions.sh
source "$LIB_DIR/versions.sh"
# shellcheck source=lib/test-secrets.sh
source "$LIB_DIR/test-secrets.sh"
# shellcheck source=lib/model-cache.sh
source "$LIB_DIR/model-cache.sh"
# shellcheck source=lib/db-snapshot.sh
source "$LIB_DIR/db-snapshot.sh"
# shellcheck source=lib/update-commands.sh
source "$LIB_DIR/update-commands.sh"
# shellcheck source=lib/compose-chain.sh
source "$LIB_DIR/compose-chain.sh"
# shellcheck source=lib/feature-checks.sh
source "$LIB_DIR/feature-checks.sh"
# shellcheck source=lib/upgrade-variants.sh
source "$LIB_DIR/upgrade-variants.sh"
# shellcheck source=lib/upgrade-search-checks.sh
source "$LIB_DIR/upgrade-search-checks.sh"

if ((DO_CLEANUP == 1)); then
    gr_log "cleanup requested"
    gr_cleanup "$TEST_ROOT_DEFAULTED"
    exit 0
fi

# ─── Resolve TO ─────────────────────────────────────────────────────────────
#
# Done here, after the libs are sourced and before any phase runs, so a bad
# assumption fails in seconds rather than 40 minutes into the scenario. Hoisted
# ahead of the multi-hop dispatcher below (rather than left where FROM used to
# be resolved beside it) because the dispatcher and --list-sources both need TO
# to derive a source list, and ver_upgrade_sources() reads it via ver_to_version()
# -- which only sees the LOCAL_IMAGE_TAG alias once it has been folded into
# $TO_VERSION, exactly as this block does.
if [[ -z "$LOCAL_IMAGE_TAG" ]]; then
    LOCAL_IMAGE_TAG="$(ver_to_version)"
fi
LOCAL_IMAGE_TAG="$(ver_normalize "$LOCAL_IMAGE_TAG")"
TO_VERSION="$LOCAL_IMAGE_TAG"
export TO_VERSION

if ((LIST_SOURCES == 1)); then
    ver_upgrade_source_plan
    exit $?
fi

# shellcheck source=lib/upgrade-multi-hop.sh
source "$LIB_DIR/upgrade-multi-hop.sh"

if [[ -z "$FROM_VERSION" ]]; then
    if [[ -n "${FROM_VERSIONS:-}" ]]; then
        gr_log "FROM_VERSIONS override in effect: ${FROM_VERSIONS} (replaces the derived source set)"
    else
        gr_log "deriving upgrade sources (OT_UPGRADE_SOURCE_MINORS=${OT_UPGRADE_SOURCE_MINORS})"
    fi
    ver_load_upgrade_plan # exits 3 under set -e when fewer hops than required (lib/versions.sh)
    declare -a _ot_sources=(${UPGRADE_SOURCES[@]+"${UPGRADE_SOURCES[@]}"})

    if ((${#_ot_sources[@]} == 0)); then
        # A derive-command subshell failure reads as EOF here, same hazard
        # backend/tests/unit/tooling/test_release_derive_loops_fail_closed.py guards for
        # scripts/release/*.sh's list-repos/list-platforms loops. Falling through
        # is safe (not silent): the single-source resolution just below
        # independently re-derives the previous release via ver_previous_version
        # and applies REQUIRE_PREVIOUS, so "derived nothing" here can never read
        # as "verified nothing" -- it reads as "let the existing, already-gated
        # single-source path decide".
        gr_warn "ver_upgrade_sources derived zero candidates -- falling back to single-source resolution"
    elif ((${#_ot_sources[@]} > 1)); then
        _ot_dispatch_multi_hop_upgrade "$TEST_ROOT" "${_ot_sources[@]}"
        # _ot_dispatch_multi_hop_upgrade always exits; unreachable.
    fi
fi

# ─── Resolve FROM ───────────────────────────────────────────────────────────
#
# Reached directly (FROM_VERSION pre-set by the caller), after a zero/one-source
# dispatcher fall-through, or inside a re-exec'd child with FROM_VERSION already
# pinned to its one hop.
if [[ -z "$FROM_VERSION" ]]; then
    if FROM_VERSION="$(TO_VERSION="$TO_VERSION" ver_previous_version)"; then
        ver_warn_if_unreleased "$FROM_VERSION"
    else
        if [[ "$REQUIRE_PREVIOUS" == "1" ]]; then
            gr_die "no published previous release found below $TO_VERSION, and REQUIRE_PREVIOUS=1"
        fi
        gr_warn "no published previous release below $TO_VERSION — nothing to upgrade FROM"
        gr_warn "this is expected for a first release; set REQUIRE_PREVIOUS=1 to make it fatal"
        mkdir -p "$TEST_ROOT"
        {
            echo "# Upgrade scenario — SKIPPED"
            echo
            echo "| Status | Assertion | Detail |"
            echo "|---|---|---|"
            echo "| SKIP | upgrade path | no published release below $TO_VERSION |"
        } >"$TEST_ROOT/REPORT.md"
        exit 0
    fi
fi
FROM_VERSION="$(ver_normalize "$FROM_VERSION")"

if ! ver_lt "$FROM_VERSION" "$TO_VERSION"; then
    gr_die "FROM ($FROM_VERSION) must be strictly older than TO ($TO_VERSION) — the migration chain is one-way"
fi

# The head the FROM release shipped with, derived from ITS OWN migration chain in
# phase 03's worktree, then compared against what the running FROM stack reports.
# That measured-vs-derived pair replaced expected-schemas.tsv, a hand-maintained
# table that nothing read and that never got its v0.4.1 row.
gr_ok "upgrade path: $FROM_VERSION  ->  $TO_VERSION"

# The generated .env pins every service through ${OT_IMAGE_TAG:-latest}. It is
# re-written for each side of the upgrade: the FROM stack must run FROM_VERSION
# throughout, the upgraded stack TO_VERSION throughout. Without this the services
# outside cp_pin_image_tag's hardcoded list (docs, the three GPU workers) would
# resolve to :latest on BOTH sides and the upgrade would not actually be tested.
export OT_TEST_IMAGE_TAG="$FROM_VERSION"

PHASE_DIR="$TEST_ROOT/.phase"
# Every assertion verdict is also written here so the summary phase counts the whole run, not
# just the phases this process executed (lib/assertions.sh). --force starts the count over.
mkdir -p "$PHASE_DIR"
TEST_ASSERT_LEDGER="$PHASE_DIR/assertions.ledger"
export TEST_ASSERT_LEDGER
((DO_FORCE == 0)) || rm -f "$TEST_ASSERT_LEDGER"
# phase, phase_done, phase_check and ensure_secrets_file are the scenarios' shared ones. The FROM
# releases of this scenario (v0.6.x and older) load the gated PyAnnote pipeline, so the secrets
# file must carry a Hugging Face token here.
SCENARIO_REQUIRES_HF_TOKEN=1
# shellcheck source=lib/scenario.sh
source "$LIB_DIR/scenario.sh"

# shellcheck source=lib/upgrade-phases-setup.sh
source "$LIB_DIR/upgrade-phases-setup.sh"
# shellcheck source=lib/upgrade-phases-backup-swap.sh
source "$LIB_DIR/upgrade-phases-backup-swap.sh"
# shellcheck source=lib/upgrade-phases-assert.sh
source "$LIB_DIR/upgrade-phases-assert.sh"
# shellcheck source=lib/upgrade-phases-rollback-prep.sh
source "$LIB_DIR/upgrade-phases-rollback-prep.sh"
# shellcheck source=lib/upgrade-phases-rollback-run.sh
source "$LIB_DIR/upgrade-phases-rollback-run.sh"
# shellcheck source=lib/backup-checks.sh
source "$LIB_DIR/backup-checks.sh"

# The local build under test, by image ID and revision (gr_assert_release_images_are_the_code_under_test).
# Asserted before the FROM release starts and again after every phase that runs `update` or
# `update-full`: both call `docker compose pull`, and only the forced `pull_policy: never` keeps a
# published tag of the same name from replacing the build. A Hub `:<version>` would otherwise turn
# the rest of the run into a rehearsal of other bytes, silently (D-050 F9).
ut_assert_release_images() {
    gr_assert_release_images_are_the_code_under_test "$LOCAL_IMAGE_TAG" backend frontend docs engine
}

phase_18_summary() {
    TEST_REPORT_FILE="${TEST_REPORT_FILE:-$TEST_ROOT/REPORT.md}"
    # as_summary deliberately returns 1 when any assertion FAILed — that is
    # how 65-rehearse.sh's `... test-upgrade.sh --yes || upgrade_rc=$?` knows
    # the run failed. But under set -o pipefail (set -euo pipefail, line 55),
    # a non-zero return from EITHER stage of `as_summary | tee -a ...` trips
    # set -e right here, on the spot — same class of bug as #617/#618, just at
    # the very last phase: it skipped the "Finished:" line, 18.done, and the
    # driver's closing banner below, discovered only because #618's other two
    # fixes let a real run finally reach this phase. RELEASE_TEST_EXIT_CODE
    # (global, read by the driver after this phase returns) carries the
    # intended non-zero verdict forward WITHOUT letting it abort the script
    # before the report is finished and phase 18 is marked done.
    RELEASE_TEST_EXIT_CODE=0
    as_summary | tee -a "$TEST_REPORT_FILE" || RELEASE_TEST_EXIT_CODE=$?
    {
        echo ""
        echo "Finished: $(date -Iseconds)"
    } >>"$TEST_REPORT_FILE"
}

# ─── Driver ─────────────────────────────────────────────────────────────────
mkdir -p "$TEST_ROOT"
exec > >(tee -a "$TEST_ROOT/run.log") 2>&1

echo "OpenTranscribe Release Test — Scenario B (upgrade ${FROM_VERSION} → ${LOCAL_IMAGE_TAG})"
echo "Started: $(date -Iseconds)"
echo "Repo:    $REPO_ROOT (commit $(git -C "$REPO_ROOT" rev-parse --short HEAD))"
echo

gr_register_exit_check _ut_drop_worktrees # pass, fail, SIGTERM/INT/HUP alike
phase 00 phase_00_preflight
phase 01 phase_01_build_local_images
phase 01b phase_01b_build_docs_image
ut_assert_release_images
phase 02 phase_02_verify_from_version
ut_ensure_from_worktree
phase 03 phase_03_prepare_v033_compose
phase 04 phase_04_start_from_stack
phase 05 phase_05_seed_data
phase 06 phase_06_snapshot_pre
phase 06b phase_06b_pre_upgrade_backup
phase 06c uv_phase_snapshot_volumes
phase 07 phase_07_swap_to_new
phase 08 phase_08_start_new
ut_assert_release_images
phase 09 phase_09_snapshot_post
phase 10 phase_10_assert_and_report
phase 11 phase_11_new_data_post_upgrade
phase 11b phase_11b_feature_checks
phase 11c phase_11c_voiceprint_upgrade
phase 12 phase_12_assert_rollback_precondition
if [[ "$ROLLBACK_REHEARSAL" == "1" ]]; then
    vu_rollback_not_offered
    phase 13 phase_13_stage_rollback_tree
    phase 14 phase_14_damage_database
    phase 14b rb_phase_14b_cross_topology_rollback
    phase 15 phase_15_restore_and_assert
    phase 16 phase_16_rollback_and_assert
    phase 17 phase_17_roll_forward_again
    ut_assert_release_images
else
    gr_warn "rollback rehearsal tail SKIPPED (ROLLBACK_REHEARSAL=0 / --no-rollback)"
fi
phase 17b uv_phase_variants
ut_assert_release_images
phase 17c phase_bc_backup_checks
phase 18 phase_18_summary

echo
echo "Done. Report: $TEST_ROOT/REPORT.md"
echo "Stack left running for inspection. Tear down with: $0 --cleanup"

# Propagate phase 18's assertion verdict as the script's own exit code (see
# phase_18_summary's comment) — deferred to here, after the report is fully
# written and every phase is marked done, rather than however set -e would
# have aborted mid-summary. Defaults to 0 for a resumed run where phase 18
# was already marked done and skipped (phase_check short-circuits it, so
# RELEASE_TEST_EXIT_CODE is never assigned).
exit "${RELEASE_TEST_EXIT_CODE:-0}"
