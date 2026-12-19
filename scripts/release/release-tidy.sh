#!/bin/bash
# OpenTranscribe — the release closing checklist's mechanical half (issue #1370).
#
# DRY-RUN BY DEFAULT: without --yes this only lists. Every deletion is delegated to an existing,
# scoped tool; nothing here removes anything itself, and nothing here ever runs
# `docker ... prune`, `-a` or `--volumes` (the host Docker daemon is shared).
#
# Usage: scripts/release/release-tidy.sh [--yes] [--base BRANCH] [--project COMPOSE_PROJECT]...
#
# Shapes (the complete list):
#   merged-branch   local branch fully merged into --base (default master): `git branch -d`,
#                   which refuses an unmerged branch or one checked out in a worktree.
#                   Never the base, master, main, release/*, or the current branch.
#   fresh-stack     `rel-*` fresh deployments from `./opentr.sh fresh-list --names`:
#                   `./opentr.sh fresh-destroy <name> --yes`.
#   test-leftovers  per --project: `./opentr.sh test-cleanup --project P` (its own registered
#                   shapes and age guard; --dry-run is passed through when not --yes).
#   scratch-trees  `/tmp/ot-redcheck.*` and the other registered test tmp shapes, through
#                   scripts/dev/cleanup-test-data.py --planes tmp (owner, shape and age guards;
#                   --execute-unambiguous only with --yes). Needs no running stack.
#   build-output   cargo target dirs: `<main>/.claude/tmp/cargo-target/hooks` (the engine hooks'
#                  dir of the main checkout, engine-cargo-hook.sh; and `.../cargo-target/engine-spikes`, the spike gates'),
#                  the per-worktree dirs `<main>/.claude/tmp/cargo-target/{hooks,engine-spikes,whisper-native}-<key>`
#                  whose worktree `git worktree list` no longer shows (a live worktree's is listed as
#                  kept), `<main>/.claude/worktrees/*/.claude/tmp/cargo-target/*`,
#                  `<main>/.claude/worktrees/*/engine/target` and the main checkout's own
#                  `engine/target`, each removed by `cargo clean --target-dir <dir>`; sizes listed.
#                  Never models/, a venv or node_modules.
#   rehearsal-runs old `ot-reltest-<kind>-<timestamp>` folders under OT_TEST_RUNS_DIR (default
#                  `<main>/.test-runs`), the NEWEST per kind kept. The one place this script
#                  removes files itself (rm -rf of a directory proven to lie inside the runs
#                  folder); a worktree the run registered shows in the list below. Refused
#                  while a rehearsal runs.
#   rehearsal-engine-copy  the shared model cache's engine tree when it still holds full copies of
#                  weights (a cache seeded before weights were hard-linked): removed with its
#                  `.seeded-from-live` marker so the next rehearsal re-seeds by link. Never models/.
#   scan-cache     the per-(component, trivy version) layer caches the release scan keeps between
#                  scans (scripts/lib/scan-db.sh trivy_keyed_cache) under `<trivy cache>/scan-cache`.
#                  A dir whose `.lock` a running scan holds is skipped. Only that folder is touched,
#                  never the pinned DB beside it.
#   result-cache   PASS records of the test pipeline's result store (scripts/pipeline/cache.py,
#                  default `<main>/.test-matrix/cache/v1`, OT_RESULT_CACHE_DIR overrides) older than
#                  OT_RESULT_CACHE_DAYS (default 30) days whose run directory is gone, through
#                  `cache.py expire` (it lists without --yes).
# A rehearsal "runs" when a container carries compose project `opentranscribe` (exact) or
# `ot-reltest-*`, or the label com.opentranscribe.release-test, or a `.stack-owners/*.lock` is
# held. Never a name prefix: the always-running `opentranscribe-homepage` container is not one.
# Listed only, never removed: git worktrees (remove by hand).
#
# OT_TIDY_OPENTR / OT_TIDY_CLEANUP_DATA / OT_TIDY_DOCKER / OT_TIDY_CARGO override the opentr.sh,
# cleanup-test-data.py, docker and cargo commands (the unit test points them at fakes).
# Exit: 0 ok · 1 a delegated step failed · 2 misuse.

set -uo pipefail
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$REPO_ROOT" || exit 2
OPENTR="${OT_TIDY_OPENTR:-$REPO_ROOT/opentr.sh}"
DOCKER="${OT_TIDY_DOCKER:-docker}"
CARGO="${OT_TIDY_CARGO:-cargo}"
# shellcheck source=scripts/release-tests/lib/main-checkout.sh
source "$REPO_ROOT/scripts/release-tests/lib/main-checkout.sh"
MAIN_ROOT="$(ot_main_checkout_root "$REPO_ROOT")"
RUNS_DIR="${OT_TEST_RUNS_DIR:-$MAIN_ROOT/.test-runs}"
RUNS_DIR="${RUNS_DIR%/}"
SHARED_CACHE="${OT_SHARED_MODEL_CACHE:-$RUNS_DIR/.shared-model-cache}"
LINK_MIN_BYTES=1048576

YES=false
BASE=master
PROJECTS=()
while [ $# -gt 0 ]; do
    case "$1" in
        --yes)
            YES=true; shift
            ;;
        --base)
            [ $# -ge 2 ] || {
                echo "--base needs a branch" >&2; exit 2
            }
            BASE="$2"; shift 2
            ;;
        --project)
            [ $# -ge 2 ] || {
                echo "--project needs a name" >&2; exit 2
            }
            PROJECTS+=("$2"); shift 2
            ;;
        -h | --help)
            sed -n '2,/^set -uo/p' "$0" | sed -e '/^set -uo/d' -e 's/^# \{0,1\}//'; exit 0
            ;;
        *)
            echo "unknown option: $1" >&2; exit 2
            ;;
    esac
done

rc=0
mode="DRY RUN (nothing will be changed; pass --yes to act)"
$YES && mode="ACTING (--yes)"
echo "release-tidy: $mode"

echo "== merged-branch (into $BASE) =="
if git rev-parse --verify --quiet "$BASE" >/dev/null; then
    current="$(git rev-parse --abbrev-ref HEAD)"
    while IFS= read -r b; do
        case "$b" in "" | "$BASE" | "$current" | master | main | release/*) continue ;; esac
        if $YES; then
            git branch -d "$b" || rc=1
        else
            echo "  would delete branch: $b"
        fi
    done < <(git branch --merged "$BASE" --format='%(refname:short)')
else
    echo "  base branch '$BASE' not found; skipped"
fi

echo "== fresh-stack (rel-*) =="
# Capture first: a failing listing must be an error, never an empty list.
if ! fresh_names="$("$OPENTR" fresh-list --names)"; then
    echo "release-tidy: '$OPENTR fresh-list --names' failed; cannot tell which fresh stacks exist" >&2
    exit 1
fi
while IFS= read -r name; do
    case "$name" in rel-*) ;; *) continue ;; esac
    if $YES; then
        "$OPENTR" fresh-destroy "$name" --yes || rc=1
    else
        echo "  would destroy fresh stack: $name"
    fi
done <<<"$fresh_names"

echo "== test-leftovers =="
if [ ${#PROJECTS[@]} -eq 0 ]; then
    echo "  no --project given; skipped"
fi
for p in "${PROJECTS[@]}"; do
    if $YES; then
        "$OPENTR" test-cleanup --project "$p" --once || rc=1
    else
        "$OPENTR" test-cleanup --project "$p" --once --dry-run || rc=1
    fi
done

echo "== scratch-trees =="
if [ -n "${OT_TIDY_CLEANUP_DATA:-}" ]; then
    cleanup_cmd=("$OT_TIDY_CLEANUP_DATA")
elif [ -x "$REPO_ROOT/backend/venv/bin/python" ]; then
    cleanup_cmd=("$REPO_ROOT/backend/venv/bin/python" "$REPO_ROOT/scripts/dev/cleanup-test-data.py")
else
    cleanup_cmd=(python3 "$REPO_ROOT/scripts/dev/cleanup-test-data.py")
fi
if $YES; then
    "${cleanup_cmd[@]}" --planes tmp --execute-unambiguous || rc=1
else
    "${cleanup_cmd[@]}" --planes tmp || rc=1
fi

# rehearsal_running: 0 when a rehearsal may be live. Fails closed (docker unreadable = running).
# Containers by compose-project label (exact) and the harness label, never by name.
rehearsal_running() {
    local rows row project label lock
    if ! rows="$("$DOCKER" ps --format '{{.Label "com.docker.compose.project"}}|{{.Label "com.opentranscribe.release-test"}}' 2>/dev/null)"; then
        echo "  cannot list containers: assuming a rehearsal is running"
        return 0
    fi
    while IFS= read -r row; do
        [ -n "$row" ] || continue
        project="${row%%|*}"
        label="${row#*|}"
        if [ "$project" = opentranscribe ] || [[ "$project" == ot-reltest-* ]] || [ -n "$label" ]; then
            echo "  rehearsal container present (project='$project' release-test='$label')"
            return 0
        fi
    done <<<"$rows"
    for lock in "$RUNS_DIR"/.stack-owners/*.lock; do
        [ -e "$lock" ] || continue
        if ! flock -n "$lock" true 2>/dev/null; then
            echo "  stack owner lock held: $lock"
            return 0
        fi
    done
    return 1
}

echo "== build-output =="
targets=()
for d in "$MAIN_ROOT/.claude/tmp/cargo-target/hooks" "$MAIN_ROOT/.claude/tmp/cargo-target/engine-spikes" \
    "$MAIN_ROOT"/.claude/worktrees/*/.claude/tmp/cargo-target/* \
    "$MAIN_ROOT"/.claude/worktrees/*/engine/target "$MAIN_ROOT/engine/target"; do
    [ -d "$d" ] && [ ! -L "$d" ] && targets+=("$d")
done
# Per-checkout target dirs (`hooks-<key>`, `engine-spikes-<key>`, `whisper-native-<key>`, key =
# ot_checkout_key of the worktree root; of the crate dir for whisper-native): the dir of a worktree
# that `git worktree list` no longer shows is stale and goes with the rest; a live one is kept.
live_target_names=" "
while read -r _ wt_path; do
    [ -n "$wt_path" ] || continue
    live_target_names+="hooks-$(ot_checkout_key "$wt_path") engine-spikes-$(ot_checkout_key "$wt_path") "
    live_target_names+="whisper-native-$(ot_checkout_key "$wt_path/tools/engine-spikes/whisper-native") "
done < <(git worktree list --porcelain | grep '^worktree ')
for d in "$MAIN_ROOT"/.claude/tmp/cargo-target/{hooks,engine-spikes,whisper-native}-*; do
    [ -d "$d" ] && [ ! -L "$d" ] || continue
    [[ "${d##*/}" =~ ^(hooks|engine-spikes|whisper-native)-[0-9a-f]{12}$ ]] || continue
    if [[ "$live_target_names" == *" ${d##*/} "* ]]; then
        echo "  kept (its checkout exists): $d ($(du -sh "$d" 2>/dev/null | cut -f1))"
    else
        targets+=("$d")
    fi
done
for d in "${targets[@]}"; do
    size="$(du -sh "$d" 2>/dev/null | cut -f1)"
    if $YES; then
        manifest="${d%%/.claude/tmp/cargo-target/*}"
        manifest="${manifest%/engine/target}/engine/Cargo.toml"
        [ -f "$manifest" ] || manifest="$MAIN_ROOT/engine/Cargo.toml"
        echo "  cleaning $d ($size)"
        "$CARGO" clean --manifest-path "$manifest" --target-dir "$d" || rc=1
    else
        echo "  would cargo clean: $d ($size)"
    fi
done
[ ${#targets[@]} -gt 0 ] || echo "  none"

echo "== rehearsal-runs ($RUNS_DIR) =="
if [ ! -d "$RUNS_DIR" ]; then
    echo "  no runs folder; skipped"
elif rehearsal_running; then
    echo "  refused: a rehearsal may be running; nothing removed"
else
    runs_real="$(cd "$RUNS_DIR" && pwd -P)"
    declare -A newest=()
    runs=()
    for d in "$runs_real"/ot-reltest-*; do
        [ -d "$d" ] && [ ! -L "$d" ] && runs+=("$d")
    done
    for d in "${runs[@]}"; do # kind = name without its trailing -YYYYMMDD-HHMMSS
        kind="$(basename "$d" | sed -E 's/-[0-9]{8}-[0-9]{6}$//')"
        [ "$(basename "$d")" \> "${newest[$kind]:-}" ] && newest[$kind]="$(basename "$d")"
    done
    for d in "${runs[@]}"; do
        name="$(basename "$d")"
        kind="$(echo "$name" | sed -E 's/-[0-9]{8}-[0-9]{6}$//')"
        [ "$name" = "${newest[$kind]}" ] && continue
        size="$(du -sh "$d" 2>/dev/null | cut -f1)"
        if $YES; then
            case "$(cd "$d" && pwd -P)" in "$runs_real"/ot-reltest-*) ;; *) continue ;; esac
            echo "  removing $d ($size)"
            rm -rf -- "$d" || rc=1
        else
            echo "  would remove run: $d ($size)"
        fi
    done
fi

echo "== rehearsal-engine-copy ($SHARED_CACHE/engine) =="
engine="$SHARED_CACHE/engine"
if [ ! -d "$engine" ] || [ -L "$engine" ]; then
    echo "  none"
else
    copied="$(find "$engine" -type f -links 1 -size +$((LINK_MIN_BYTES - 1))c -printf '%s\n' | awk '{s+=$1} END {print s+0}')"
    if [ "$copied" -le 0 ]; then
        echo "  weights are hard-linked (nothing to reclaim)"
    elif rehearsal_running; then
        echo "  refused: a rehearsal may be running; $copied bytes of real-copied weights left"
    elif $YES; then
        engine_real="$(cd "$engine" && pwd -P)"
        runs_root="$(cd "$RUNS_DIR" && pwd -P)"
        case "$engine_real" in "$runs_root"/*/engine) ;; *)
            echo "  refused: $engine_real is not inside $runs_root" >&2; exit 1
            ;;
        esac
        echo "  removing $engine_real ($copied bytes of real-copied weights)"
        rm -rf -- "$engine_real" && rm -f -- "$SHARED_CACHE/.seeded-from-live" || rc=1
    else
        echo "  would remove the real-copied engine tree: $engine ($copied bytes); the next rehearsal re-seeds by hard link"
    fi
fi

echo "== scan-cache =="
scan_cache_root="${TRIVY_CACHE_DIR:-${XDG_CACHE_HOME:-${HOME:-/nonexistent}/.cache}/trivy}/scan-cache"
found_cache=false
for d in "$scan_cache_root"/*/; do
    [ -d "$d" ] && [ ! -L "${d%/}" ] || continue
    d="${d%/}"
    found_cache=true
    if ! flock -n "$d.lock" true 2>/dev/null && [ -e "$d.lock" ]; then
        echo "  in use by a running scan: $d"
        continue
    fi
    size="$(du -sh "$d" 2>/dev/null | cut -f1)"
    if $YES; then
        echo "  removing $d ($size)"
        rm -rf -- "$d" "$d.lock" || rc=1
    else
        echo "  would remove scan cache: $d ($size)"
    fi
done
$found_cache || echo "  none"

echo "== result-cache (records older than ${OT_RESULT_CACHE_DAYS:-30} days whose run is gone) =="
if [[ -f "$REPO_ROOT/scripts/pipeline/cache.py" ]]; then
    expire_args=(expire --days "${OT_RESULT_CACHE_DAYS:-30}")
    $YES && expire_args+=(--yes)
    python3 -I "$REPO_ROOT/scripts/pipeline/cache.py" --repo "$REPO_ROOT" "${expire_args[@]}" || {
        echo "release-tidy: the result-cache expiry failed" >&2
        rc=1
    }
else
    echo "  no scripts/pipeline/cache.py; skipped"
fi

echo "== listed only (remove by hand) =="
git worktree list | sed 's/^/  worktree: /'
exit "$rc"
