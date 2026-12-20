#!/bin/bash
# Build the release candidate LOCALLY. Publishes nothing.
#
# The whole point of a separate build stage is that the artifact exists and can be
# scanned and rehearsed before anything reaches Docker Hub, and so that publish can then push
# those very images rather than rebuild them — :latest is what every
# existing user pulls, so it must not move before the scenarios pass.
#
# Records every leg's image ID in .release/<version>/legs.tsv: 80-publish.sh pushes exactly
# these images (no rebuild) and refuses if one no longer matches.
#
# Asserts the build-arg contract afterwards: an image reporting version "unknown"
# is a release-process failure, not a cosmetic one (issues #411).
#
# RELEASE_HOST_ARCH_ONLY=1 (`release.sh --host-arch-only`): build only the legs matching
# this host's architecture and never contact the remote builder. A recorded exception, not a
# pass: every-declared-leg-built is not-measured+waived (warn) and .release/<v>/host-arch-only
# is written beside legs.tsv so 80-publish.sh / 90-promote.sh refuse a partial release.
#
# Exit: 0 built · 1 build or verification failed

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
cd "$REPO_ROOT" || exit 2

VERSION="${1:-${RELEASE_VERSION:-}}"
JSON_OUT="${JSON_OUT:-false}"
RED='\033[0;31m'
GREEN='\033[0;32m'
BLUE='\033[0;34m'
NC='\033[0m'

: "${VERSION:?40-build.sh needs a version}"

# Severities from release-criteria.yaml; outcomes from here. Bidirectional — see
# criteria-lib.sh. Exported because the consumer lives across a file boundary.
export STAGE_ID=build
# shellcheck source=scripts/release/criteria-lib.sh
source "$SCRIPT_DIR/criteria-lib.sh"
# shellcheck source=scripts/lib/ffmpeg-build-cache.sh
source "$REPO_ROOT/scripts/lib/ffmpeg-build-cache.sh"

# Emits the criteria recorded SO FAR and exits the ORIGINAL code. Not
# criteria_assert_all_checked: on an early exit the later criteria genuinely were not
# checked, and the library exits 2 for that, which would turn this stage's gate failure (1)
# into a pipeline-misuse code.
build_fail_out() {
    criteria_fail_out "$1" "\"fix the build, then re-run: ./scripts/release/release.sh build $VERSION\""
}

echo -e "${BLUE}Building ${VERSION} locally (nothing will be pushed)${NC}" >&2

# EVERY declared architecture leg is built, not just the host's (issue #667).
#
# This used to be a single `docker-build-push.sh all`, which in BUILD_MODE=local builds the
# HOST architecture only — so the arm64 legs of lite/frontend/docs simply did not exist when
# the scan stage ran, and the scan could not have examined them even in principle. Since the
# scan stage now covers every leg and fails closed on any it cannot obtain, the build stage
# has to produce them, or every release would (correctly) stop at `scan`.
#
# One invocation per leg because `--load` cannot export a multi-arch manifest; the layer cache
# makes repeats of an already-built leg cheap. arm64 legs need USE_REMOTE_BUILDER=true or they
# run under QEMU (hours, not minutes) — it is passed through rather than defaulted here so an
# operator can still see and override it.
HOST_PLATFORM="$(docker version --format '{{.Server.Os}}/{{.Server.Arch}}' 2>/dev/null || echo linux/amd64)"

legs_built=0
legs_declared=0
failed_leg=""

# One leg, one `docker-build-push.sh` call. Start/end lines carry a UTC timestamp and the
# duration, so the cost of each leg is readable from the log (RELEASE_SPEED_PLAN R9(2)).
build_leg() {
    local component="$1" platform="$2" use_remote leg_start rc=0
    use_remote="${USE_REMOTE_BUILDER:-false}"
    [[ "$platform" != "$HOST_PLATFORM" ]] && use_remote=true
    leg_start=$(date +%s)
    echo -e "${BLUE}  build leg ${component} ${platform} start $(date -u +%FT%TZ)${NC}" >&2
    # BUILD_CACHE_REGISTRY passed through (default remains OFF, set by
    # docker-build-push.sh's build_cache_args -- deliberately not defaulted to true
    # here). `build_cache_args` scopes this correctly for BUILD_MODE=local when opted
    # in -- read-only (`--cache-from`), never `--cache-to` (a registry cache WRITE,
    # which local mode's "publishes nothing" contract forbids) -- and stores it as a
    # `:buildcache-*` tag in the component's OWN repo, never touching `:vX.Y.Z`/`:latest`.
    # It stays an unmeasured, explicit opt-in (`BUILD_CACHE_REGISTRY=true
    # ./scripts/release/release.sh build ...`) -- see test_build_registry_cache_optin.py's
    # docstring for why that bar exists. 80-publish.sh no longer builds (issue #938's
    # "publish repeats this stage's work" is gone: it pushes these legs), so this is the
    # only build in a release.
    PLATFORMS="$platform" BUILD_MODE=local PUSH_LATEST=false \
        SKIP_SECURITY_SCAN=true VERSION="$VERSION" \
        USE_REMOTE_BUILDER="$use_remote" \
        BUILD_CACHE_REGISTRY="${BUILD_CACHE_REGISTRY:-false}" \
        ./scripts/build/docker-build-push.sh "$component" || rc=$?
    echo -e "${BLUE}  build leg ${component} ${platform} end $(date -u +%FT%TZ) rc=${rc} duration_s=$(($(date +%s) - leg_start))${NC}" >&2
    return "$rc"
}

# --- BEGIN host-leg-pool ---
# (extracted verbatim and driven against a fake build_leg by
#  backend/tests/unit/tooling/test_build_host_leg_pool.py: keep the markers)
# run_host_legs <jobs> <component|platform>...: build the legs at most <jobs> at a time, each with its own log.
# Sets host_pool_built (legs that built) and host_pool_failed ("<component> <platform>" of the FIRST
# failed leg in declared order, else ""). After a failure no further leg is started; the legs already
# running are waited for, never signalled. Logs replay in declared order. Finished legs are found by
# polling `kill -0` and reaped with `wait <pid>` (a leg whose status cannot be read counts as failed):
# `wait -n` was measured to lose a job that ended during a command substitution (exit 127).
host_pool_built=0
host_pool_failed=""
run_host_legs() {
    local jobs="$1" n next=0 running=0 aborted=false i rc
    shift
    local -a pool_legs=("$@") pids=() logs=() leg_rc=() reaped=()
    n=${#pool_legs[@]}
    host_pool_built=0
    host_pool_failed=""
    ((jobs >= 1)) || jobs=1
    while ((next < n || running > 0)); do
        while ((next < n && running < jobs)) && [[ "$aborted" == false ]]; do
            logs[next]="$(mktemp -t ot-build-host.XXXXXX)"
            build_leg "${pool_legs[next]%%|*}" "${pool_legs[next]##*|}" >"${logs[next]}" 2>&1 &
            pids[next]=$!
            echo -e "${BLUE}  build leg ${pool_legs[next]%%|*} ${pool_legs[next]##*|} started ($((next + 1))/${n}, at most ${jobs} at once)${NC}" >&2
            next=$((next + 1))
            running=$((running + 1))
        done
        ((running > 0)) || break
        for ((i = 0; i < next; i++)); do
            [[ -z "${reaped[i]:-}" ]] || continue
            kill -0 "${pids[i]}" 2>/dev/null && continue
            rc=0
            wait "${pids[i]}" || rc=$?
            leg_rc[i]=$rc
            reaped[i]=1
            running=$((running - 1))
            [[ "$rc" == 0 ]] || aborted=true
            echo -e "${BLUE}  build leg ${pool_legs[i]%%|*} ${pool_legs[i]##*|} finished rc=${rc}${NC}" >&2
        done
        ((running == 0)) || sleep 0.2
    done
    for ((i = 0; i < next; i++)); do
        cat "${logs[i]}" >&2
        rm -f "${logs[i]}"
        if [[ "${leg_rc[i]:-1}" == 0 ]]; then
            host_pool_built=$((host_pool_built + 1))
        elif [[ -z "$host_pool_failed" ]]; then
            host_pool_failed="${pool_legs[i]%%|*} ${pool_legs[i]##*|}"
        fi
    done
}
# --- END host-leg-pool ---

host_legs=()
remote_legs=()
while IFS=$'\t' read -r component _capability platforms; do
    IFS=',' read -r -a plats <<<"$platforms"
    for platform in "${plats[@]}"; do
        [[ -n "$platform" ]] || continue
        legs_declared=$((legs_declared + 1))
        if [[ "$platform" == "$HOST_PLATFORM" ]]; then
            host_legs+=("${component}|${platform}")
        else
            remote_legs+=("${component}|${platform}")
        fi
    done
done < <(./scripts/build/docker-build-push.sh list-platforms)

HOST_ONLY=false
[[ "${RELEASE_HOST_ARCH_ONLY:-}" == "1" || "${RELEASE_HOST_ARCH_ONLY:-}" == "true" ]] && HOST_ONLY=true
skipped_remote=0
if [[ "$HOST_ONLY" == "true" ]]; then
    skipped_remote=${#remote_legs[@]}
    remote_legs=()
    echo -e "${BLUE}host-arch-only: ${skipped_remote} non-host leg(s) will NOT be built; this release cannot be published${NC}" >&2
fi

# ── Skip a build that already happened on this content ─────────────────────────
#
# A re-run used to rebuild every leg, and with a wall-clock BUILD_TIME every leg got a new image
# ID, so legs.tsv was rewritten and the scan, rehearse and test evidence recorded against the
# first build silently stopped describing what would ship. The legs are now reused when
# legs.meta says they were built from a CLEAN tree whose content (`HEAD^{tree}`,
# https://git-scm.com/docs/gitrevisions) is HEAD's, at a commit that is HEAD or an ancestor of it,
# with the same host-arch-only choice, and every recorded leg tag still names the recorded image ID
# (the same ID check as 70-tag.sh's reuse_evidence_ok). An empty commit on top of the build reuses
# it; a rebased or amended commit (same content, not a descendant) builds, because the images'
# revision label would then name a commit outside HEAD's history and the rehearsal's provenance
# guard (gr_assert_image_is_the_code_under_test) refuses that. "Clean" counts untracked files: they
# reach the build context but not the tree. Anything else builds. RELEASE_BUILD_FORCE=1 always builds.
#
# --- BEGIN build-reuse ---
# (extracted verbatim and driven against a fake docker by
#  backend/tests/unit/tooling/test_build_reuses_legs_at_head.py — keep the markers)
build_reuse_why=""
build_reuse_ok() {
    local legs="$1" meta="$2" head head_tree rec_sha rec_tree rec_clean rec_host_only tag want have
    build_reuse_why=""
    if [[ "${RELEASE_BUILD_FORCE:-0}" == "1" ]]; then
        build_reuse_why="RELEASE_BUILD_FORCE=1"; return 1
    fi
    if [[ ! -s "$legs" || ! -s "$meta" ]]; then
        build_reuse_why="no previous build record ($legs, $meta)"; return 1
    fi
    head="$(git rev-parse HEAD 2>/dev/null || true)"
    head_tree="$(git rev-parse 'HEAD^{tree}' 2>/dev/null || true)"
    rec_sha="$(sed -n 's/^sha=//p' "$meta")"
    rec_tree="$(sed -n 's/^tree=//p' "$meta")"
    rec_clean="$(sed -n 's/^clean=//p' "$meta")"
    rec_host_only="$(sed -n 's/^host_only=//p' "$meta")"
    if [[ "$rec_clean" != "yes" ]]; then
        build_reuse_why="the recorded build was made from a tree with uncommitted changes"; return 1
    fi
    if [[ -n "$(git status --porcelain 2>/dev/null)" ]]; then
        build_reuse_why="the tree has uncommitted changes (untracked files included)"; return 1
    fi
    # A legs.meta written before the tree was recorded: the clean commit's own tree is what it built.
    [[ -n "$rec_tree" ]] || rec_tree="$(git rev-parse --verify --quiet "${rec_sha}^{tree}" 2>/dev/null || true)"
    if [[ -z "$head_tree" || "$rec_tree" != "$head_tree" ]]; then
        build_reuse_why="built at ${rec_sha:-unknown} (tree ${rec_tree:-unknown}), HEAD is ${head:-unknown} (tree ${head_tree:-unknown})"; return 1
    fi
    if [[ "$rec_sha" != "$head" ]] && ! git merge-base --is-ancestor "$rec_sha" "$head" 2>/dev/null; then
        build_reuse_why="built at ${rec_sha}, which is not an ancestor of HEAD ${head} (same content, rewritten history)"; return 1
    fi
    if [[ "$rec_host_only" != "${HOST_ONLY:-false}" ]]; then
        build_reuse_why="recorded host_only=${rec_host_only:-unset}, this run host_only=${HOST_ONLY:-false}"; return 1
    fi
    while IFS=$'\t' read -r _ _ _ tag want; do
        have="$(docker image inspect "$tag" --format '{{.Id}}' 2>/dev/null || true)"
        if [[ -z "$want" || "$have" != "$want" ]]; then
            build_reuse_why="$tag is no longer the recorded image"; return 1
        fi
    done <"$legs"
    return 0
}
# --- END build-reuse ---
LEGS_FILE="${OT_LEGS_FILE:-.release/${VERSION}/legs.tsv}"
LEGS_META="${LEGS_FILE%.tsv}.meta"
# What this build is built from, taken before any leg starts: legs.meta records it as clean only
# if the tree was clean here and is the same clean tree when the last leg is done.
BUILD_START_TREE="$(git rev-parse 'HEAD^{tree}')"
BUILD_START_CLEAN=yes
[[ -z "$(git status --porcelain 2>/dev/null)" ]] || BUILD_START_CLEAN=no
BUILD_REUSED=false
if build_reuse_ok "$LEGS_FILE" "$LEGS_META"; then
    BUILD_REUSED=true
    legs_built=$((${#host_legs[@]} + ${#remote_legs[@]}))
    host_legs=()
    remote_legs=()
    echo -e "${GREEN}build: reusing the ${legs_built} leg(s) built from this content (${LEGS_META}); RELEASE_BUILD_FORCE=1 rebuilds${NC}" >&2
else
    echo -e "${BLUE}build: building (${build_reuse_why})${NC}" >&2
fi

# The ffmpeg compile (about 40 minutes) is kept in a local cache directory every leg with an ffmpeg
# stage imports (scripts/lib/ffmpeg-build-cache.sh). Seeding it costs one compile on the container
# builder, so it is opt-in here (OT_BUILD_FFMPEG_CACHE_SEED=true) or explicit
# (scripts/build/ffmpeg-cache.sh seed); a failed seed is a warning, the legs still build normally.
if [[ "$BUILD_REUSED" != "true" ]]; then
    if [[ "${OT_BUILD_FFMPEG_CACHE_SEED:-false}" == "true" ]] &&
        ! { ffmpeg_cache_current backend && ffmpeg_cache_current engine; }; then
        ffmpeg_cache_seed >&2 || echo -e "${RED}ffmpeg cache: seeding failed; the legs build without it${NC}" >&2
    fi
    for ffmpeg_kind in backend engine; do
        if ffmpeg_cache_current "$ffmpeg_kind"; then
            echo -e "${BLUE}build: ffmpeg ${ffmpeg_kind} stage imports the local cache${NC}" >&2
        else
            echo -e "${BLUE}build: ffmpeg ${ffmpeg_kind} cache not current (scripts/build/ffmpeg-cache.sh seed)${NC}" >&2
        fi
    done
fi

# R4, OPT-IN and default OFF (measure the arm64 chain's length first; RELEASE_SPEED_PLAN R4):
# the non-host legs run on the remote builder as one background chain, serial among
# themselves, while host legs run here. Builder selection is per-process (BUILDX_BUILDER in
# docker-build-push.sh), so the two chains no longer race on a global `buildx use`. Every
# leg must still pass: each chain's exit status is reaped and either failure fails closed.
# Without the opt-in every leg runs serially (host legs first, then non-host), as before.
if [[ "${OT_BUILD_REMOTE_CONCURRENT:-false}" == "true" ]]; then
    ordered_host=("${host_legs[@]}")
    remote_log="$(mktemp -t ot-build-remote.XXXXXX)"
    (
        for leg in "${remote_legs[@]}"; do
            build_leg "${leg%%|*}" "${leg##*|}" || {
                echo "${leg}" >"${remote_log}.failed"; exit 1
            }
        done
    ) >"$remote_log" 2>&1 &
    remote_pid=$!
    for leg in "${ordered_host[@]}"; do
        if build_leg "${leg%%|*}" "${leg##*|}"; then
            legs_built=$((legs_built + 1))
        else
            failed_leg="${leg%%|*} ${leg##*|}"
            break
        fi
    done
    if wait "$remote_pid"; then
        legs_built=$((legs_built + ${#remote_legs[@]}))
    elif [[ -z "$failed_leg" ]]; then
        failed_leg="$(tr '|' ' ' <"${remote_log}.failed" 2>/dev/null || echo 'a remote leg')"
    fi
    cat "$remote_log" >&2
    rm -f "$remote_log" "${remote_log}.failed"
else
    # Host-arch legs run through a bounded pool (run_host_legs, above): at most OT_BUILD_HOST_JOBS
    # (default 3) at once, ON by default since the build measured 391 s warm serially;
    # OT_BUILD_HOST_CONCURRENT=false restores the serial order. It is safe to overlap because the legs
    # share no mutable state: docker-build-push.sh's only temp path is a unique mktemp, per-leg image
    # tags are distinct (a component's host leg is built once; its bare tag is re-pointed after the
    # pool), builder choice is per-process, every base image is digest-pinned, and the shared cache
    # mounts are either concurrency-safe (pip, npm) or `sharing=locked` (the engine's cargo target dir,
    # so engine legs queue on it rather than race). Identical stages in flight at once (the ffmpeg
    # stage of two backend legs) are built once by BuildKit. Fail-closed is unchanged: every started
    # leg is reaped, the first failure in declared order is named, and legs.tsv still records and
    # checks every leg's image ID and architecture below.
    if [[ "${OT_BUILD_HOST_CONCURRENT:-true}" == "true" && ${#host_legs[@]} -gt 0 ]]; then
        run_host_legs "${OT_BUILD_HOST_JOBS:-3}" "${host_legs[@]}"
        legs_built=$((legs_built + host_pool_built))
        failed_leg="$host_pool_failed"
        host_legs=()
    fi
    for leg in "${host_legs[@]}" "${remote_legs[@]}"; do
        [[ -n "$leg" ]] || continue
        [[ -z "$failed_leg" ]] || break
        if build_leg "${leg%%|*}" "${leg##*|}"; then
            legs_built=$((legs_built + 1))
        else
            failed_leg="${leg%%|*} ${leg##*|}"
            break
        fi
    done
fi

if [[ -n "$failed_leg" ]]; then
    echo -e "${RED}build failed: ${failed_leg}${NC}" >&2
    record platform-table-readable pass "$legs_declared leg(s) declared"
    record every-declared-leg-built fail \
        "${failed_leg} failed after ${legs_built} leg(s) built" \
        "read the build output above; USE_REMOTE_BUILDER=true is required for a non-host arch"
    build_fail_out 1
fi

# Zero declared legs is COULD NOT CHECK, never "nothing to build" — the same rule the scan
# stage applies to an empty platform list. A silently empty table would otherwise let this
# stage pass having built nothing, and `scan` would then find nothing to scan.
if ((legs_declared == 0)); then
    record platform-table-readable not-measured \
        "docker-build-push.sh list-platforms yielded no legs" \
        "./scripts/build/docker-build-push.sh list-platforms"
    record every-declared-leg-built not-measured "no legs were declared"
    echo -e "${RED}no legs built — could not derive the platform table${NC}" >&2
    build_fail_out 1
fi
record platform-table-readable pass "$legs_declared leg(s) declared"
if [[ "$HOST_ONLY" == "true" ]]; then
    record every-declared-leg-built not-measured \
        "host-arch-only: ${skipped_remote} non-host legs not built" \
        "run ./scripts/release/release.sh build ${VERSION} without --host-arch-only before publish" waived
elif [[ "$BUILD_REUSED" == "true" ]]; then
    record every-declared-leg-built pass "$legs_built leg(s) reused: built at HEAD from a clean tree, image IDs unchanged"
else
    record every-declared-leg-built pass "$legs_built leg(s) built"
fi
echo -e "${GREEN}built ${legs_built} architecture leg(s)${NC}" >&2

# ── The bare repo:vX.Y.Z tag must name the HOST leg ──────────────────────────────────
#
# `--load` cannot export a multi-arch manifest, so the loop above ran ONE build per declared
# platform and every one of them also wrote the bare `repo:$VERSION` tag. Docker tags are not
# additive: the LAST writer wins. The platform table lists amd64 before arm64, so on this amd64
# host `opentranscribe-frontend:$VERSION`, `opentranscribe-docs:$VERSION` and
# `opentranscribe-backend-lite:$VERSION` all ended up pointing at the ARM64 leg.
#
# This is a CORRECTNESS bug, not a cosmetic one, and it is invisible downstream:
#   * `test-fresh-install.sh:237-263` and `test-lite-mode.sh:243-252` reuse `repo:$VERSION`
#     when it already exists locally (no architecture check) — so the rehearsal that is
#     supposed to prove this release installs would run a foreign-arch image under QEMU, or
#     die with `exec format error`, for a reason that says nothing about the release.
#   * `security-scan.sh`'s local resolution DOES search leg tags, but frontend/docs had none
#     to find in local mode (fixed alongside this, in docker-build-push.sh's build_tag_args),
#     so it fell through to a Hub pull of a tag that is not published yet → COULD NOT SCAN.
#
# The loop's own baked-version check below already knew this ("checking [the bare tag] would
# silently test a different artifact depending on table ordering") and worked around it by
# using the leg tag. That was the right call for that one check and left every OTHER consumer
# holding the ambiguous tag. Re-pointing it here fixes it once, for all of them.
#
# Deliberately a re-TAG, not a rebuild: the host leg was just built and the leg tag is
# unambiguous, so this is a pointer move with no chance of producing different bytes.
#
# --- BEGIN bare-tag-host-arch ---
# (extracted verbatim and driven against a fake docker by
#  backend/tests/unit/tooling/test_build_bare_tag_host_arch.py — keep the markers)
declare -A ALL_REPO_FOR_COMPONENT=()
while IFS=$'\t' read -r component repo; do
    [[ -n "$component" && -n "$repo" ]] || continue
    ALL_REPO_FOR_COMPONENT["$component"]="$repo"
done < <(./scripts/security/security-scan.sh list-repos)

host_arch="${HOST_PLATFORM#linux/}"
bare_retagged=0
bare_wrong=()
bare_no_host_leg=()
while IFS=$'\t' read -r component capability platforms; do
    repo="${ALL_REPO_FOR_COMPONENT[${component}]:-}"
    [[ -n "$repo" ]] || continue
    if [[ ",${platforms}," != *",${HOST_PLATFORM},"* ]]; then
        bare_no_host_leg+=("${component}")
        continue
    fi
    leg_tag="${repo}:${VERSION}-${capability}-${host_arch}"
    if ! docker tag "$leg_tag" "${repo}:${VERSION}" 2>/dev/null; then
        bare_wrong+=("${component}: no ${leg_tag} to re-tag from")
        continue
    fi
    # Read the artefact back, never the command's exit status: `docker tag` succeeding says
    # only that a name was written. Same discipline as security-scan.sh's post-pull check.
    actual="$(docker image inspect "${repo}:${VERSION}" --format '{{.Architecture}}' 2>/dev/null)"
    if [[ "$actual" != "$host_arch" ]]; then
        bare_wrong+=("${repo}:${VERSION} reports '${actual:-<unreadable>}', expected ${host_arch}")
        continue
    fi
    echo -e "${GREEN}PASS  ${repo}:${VERSION} -> ${host_arch} leg${NC}" >&2
    bare_retagged=$((bare_retagged + 1))
done < <(./scripts/build/docker-build-push.sh list-platforms)

if ((${#bare_wrong[@]})); then
    record bare-tag-is-host-arch fail "${bare_wrong[*]}" \
        "./scripts/release/release.sh build $VERSION   # the host leg did not build, or its leg tag is missing"
    echo -e "${RED}the bare :$VERSION tag does not name the ${host_arch} leg: ${bare_wrong[*]}${NC}" >&2
    build_fail_out 1
elif ((bare_retagged == 0)); then
    # Zero checked is COULD NOT CHECK, never "nothing to do" — the same empty-set rule the
    # legs_declared branch above applies. A host with no matching leg for ANY component would
    # otherwise pass this silently while every rehearsal ran a foreign image.
    record bare-tag-is-host-arch not-measured \
        "no component declares a ${HOST_PLATFORM} leg (${bare_no_host_leg[*]:-none listed})" \
        "build on a host matching one of the declared platforms"
else
    record bare-tag-is-host-arch pass \
        "$bare_retagged bare tag(s) point at the ${host_arch} leg"
fi
# --- END bare-tag-host-arch ---

# ── Record the image ID of every leg, so publish can push EXACTLY these bytes ────────
#
# 80-publish.sh no longer rebuilds: it pushes the leg tags this stage produced and assembles
# the indexes from the pushed digests. "Exactly these bytes" is only checkable against
# something written down NOW, so the local image ID (the config digest on a classic-store
# daemon) and architecture of each leg go to .release/<version>/legs.tsv. Publish refuses
# (exit 1, naming the leg) when a leg's ID no longer matches — a rebuild or re-tag between
# build and publish would otherwise ship bytes that scan and rehearse never saw.
#
# The architecture is read back too: an arm64 leg `--load`ed from the remote builder is only
# a name in the local daemon, and BuildKit does not reject a wrong-arch base (see
# docker-build-push.sh's build_platforms note). The file is written only if EVERY leg
# resolved, atomically, so a half-written file can never read as a complete one.
#
# --- BEGIN leg-image-ids ---
# (extracted verbatim and driven against a fake docker by
#  backend/tests/unit/tooling/test_publish_pushes_built_legs.py — keep the markers)
LEGS_FILE="${LEGS_FILE:-${OT_LEGS_FILE:-.release/${VERSION}/legs.tsv}}"
leg_rows=()
leg_problems=()
while IFS=$'\t' read -r component capability platforms; do
    leg_repo="${ALL_REPO_FOR_COMPONENT[${component}]:-}"
    if [[ -z "$leg_repo" ]]; then
        leg_problems+=("${component}: no repository in security-scan.sh list-repos")
        continue
    fi
    IFS=',' read -r -a leg_plats <<<"$platforms"
    for leg_platform in "${leg_plats[@]}"; do
        [[ -n "$leg_platform" ]] || continue
        [[ "${HOST_ONLY:-false}" == "true" && "$leg_platform" != "${HOST_PLATFORM:-}" ]] && continue
        leg_arch="${leg_platform#linux/}"
        leg_tag="${leg_repo}:${VERSION}-${capability}-${leg_arch}"
        leg_id="$(docker image inspect "$leg_tag" --format '{{.Id}}' 2>/dev/null)"
        leg_actual_arch="$(docker image inspect "$leg_tag" --format '{{.Architecture}}' 2>/dev/null)"
        if [[ -z "$leg_id" ]]; then
            leg_problems+=("${leg_tag}: no local image ID")
        elif [[ "$leg_actual_arch" != "$leg_arch" ]]; then
            leg_problems+=("${leg_tag}: reports architecture '${leg_actual_arch:-<unreadable>}', expected ${leg_arch}")
        else
            leg_rows+=("${component}"$'\t'"${leg_repo}"$'\t'"${leg_platform}"$'\t'"${leg_tag}"$'\t'"${leg_id}")
        fi
    done
done < <(./scripts/build/docker-build-push.sh list-platforms)

if ((${#leg_problems[@]})); then
    record leg-image-ids-recorded fail "${leg_problems[*]}" \
        "./scripts/release/release.sh build $VERSION   # a declared leg is missing or is the wrong architecture"
    echo -e "${RED}could not capture every leg's image ID: ${leg_problems[*]}${NC}" >&2
    build_fail_out 1
elif ((${#leg_rows[@]} == 0)); then
    record leg-image-ids-recorded not-measured "no legs resolved, so nothing was recorded" \
        "./scripts/build/docker-build-push.sh list-platforms"
    build_fail_out 1
else
    mkdir -p "$(dirname "$LEGS_FILE")"
    printf '%s\n' "${leg_rows[@]}" >"${LEGS_FILE}.tmp" && mv "${LEGS_FILE}.tmp" "$LEGS_FILE"
    record leg-image-ids-recorded pass "${#leg_rows[@]} leg image ID(s) -> ${LEGS_FILE}"
fi
# --- END leg-image-ids ---

# What build_reuse_ok compares on the next run: the commit, its tree, whether the tree was clean
# from the first leg to the last (a dirty tree's images do not belong to any commit) and the
# host-arch-only choice.
build_tree_clean="$BUILD_START_CLEAN"
[[ -z "$(git status --porcelain 2>/dev/null)" && "$(git rev-parse 'HEAD^{tree}')" == "$BUILD_START_TREE" ]] || build_tree_clean=no
printf 'sha=%s\ntree=%s\nclean=%s\nhost_only=%s\n' "$(git rev-parse HEAD)" "$BUILD_START_TREE" "$build_tree_clean" "$HOST_ONLY" >"${LEGS_META}.tmp" &&
    mv "${LEGS_META}.tmp" "$LEGS_META"

# Every failure above exited, so legs.tsv was just written. The marker is the ledger evidence
# 80-publish.sh / 90-promote.sh read to refuse a partial release; a full build clears it.
HOST_ONLY_MARKER="$(dirname "$LEGS_FILE")/host-arch-only"
if [[ "$HOST_ONLY" == "true" ]]; then
    echo "host-arch-only: ${skipped_remote} non-host legs not built" >"$HOST_ONLY_MARKER"
else
    rm -f "$HOST_ONLY_MARKER"
fi

# The image must be able to state what it is. This is the check that would have
# caught the build-arg omission in the documented `docker build` commands.
#
# Every backend-derived component from `docker-build-push.sh list-platforms`
# is checked, not just `backend` (issue #680) — `all` also builds `lite` now,
# and frontend/docs declare no APP_VERSION build-arg contract at all (frontend
# takes its version from package.json, docs bakes OT_VERSION separately), so
# only the two backend images (backend/Dockerfile.prod, targets cuda and lite) have an
# APP_VERSION contract to verify. The engine has no APP_VERSION build arg either;
# every leg `build_one_leg` builds carries the OCI label
# org.opencontainers.image.version (build_identity_labels), which is the documented
# place for an image's version (OCI image-spec, annotations), so the engine's version
# is read from that label.
DOCKERHUB_USERNAME="${DOCKERHUB_USERNAME:-davidamacey}"
declare -A REPO_FOR_COMPONENT=(
    [backend]="${DOCKERHUB_USERNAME}/opentranscribe-backend"
    [lite]="${DOCKERHUB_USERNAME}/opentranscribe-backend-lite"
    [engine]="${DOCKERHUB_USERNAME}/opentranscribe-engine"
    ["engine-lite"]="${DOCKERHUB_USERNAME}/opentranscribe-engine-lite"
    ["engine-rtx40"]="${DOCKERHUB_USERNAME}/opentranscribe-engine-rtx40"
    ["engine-rtx50"]="${DOCKERHUB_USERNAME}/opentranscribe-engine-rtx50"
    ["engine-sm90"]="${DOCKERHUB_USERNAME}/opentranscribe-engine-sm90"
    ["engine-sm75"]="${DOCKERHUB_USERNAME}/opentranscribe-engine-sm75"
)

# --- BEGIN baked-version-read ---
# The version an image states about itself: the engine in its OCI version label, the backend
# images in their APP_VERSION env. Metadata read, not a container: `docker run` on a CUDA image
# attaches every GPU (nvidia default runtime + NVIDIA_VISIBLE_DEVICES), including ones this
# project must not touch.
baked_version_of() {
    local component="$1" leg_tag="$2"
    case "$component" in
        engine | engine-*)
            docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.version"}}' \
                "${leg_tag}" 2>/dev/null | tail -n1 | tr -d '\r'
            ;;
        *)
            docker image inspect --format '{{range .Config.Env}}{{println .}}{{end}}' \
                "${leg_tag}" 2>/dev/null | sed -n 's/^APP_VERSION=//p' | tail -n1 | tr -d '\r'
            ;;
    esac
}
# --- END baked-version-read ---

status=pass
declare -A baked_by_component=()
baked_checked=0
baked_wrong=()
no_host_leg=()
while IFS=$'\t' read -r component capability platforms; do
    repo="${REPO_FOR_COMPONENT[${component}]:-}"
    [ -n "$repo" ] || continue

    # Run the HOST-architecture leg by its own leg tag, not the bare :VERSION tag.
    #
    # Two reasons. `docker run` cannot execute a foreign-architecture image without QEMU, so a
    # non-host leg would fail here for a reason that says nothing about the build-arg contract.
    # And building several legs leaves the bare `repo:$VERSION` tag pointing at whichever leg
    # was built LAST — so checking it would silently test a different artifact depending on
    # table ordering. The leg tag is unambiguous.
    #
    # Non-host legs are therefore NOT run-checked here. They are not unchecked overall: the
    # scan stage examines every leg, and 80-publish.sh verifies each published leg's declared
    # platform and cross-arch size equivalence.
    if [[ ",${platforms}," != *",${HOST_PLATFORM},"* ]]; then
        echo -e "${BLUE}SKIP  ${component}: no ${HOST_PLATFORM} leg to run here (declares ${platforms})${NC}" >&2
        no_host_leg+=("${component} (declares ${platforms})")
        continue
    fi
    leg_tag="${repo}:${VERSION}-${capability}-${HOST_PLATFORM#linux/}"

    baked=$(baked_version_of "$component" "$leg_tag")
    baked_by_component["$component"]="$baked"

    baked_checked=$((baked_checked + 1))
    if [[ "$baked" != "$VERSION" ]]; then
        echo -e "${RED}FAIL  ${component} image reports '${baked:-<empty>}', expected ${VERSION}${NC}" >&2
        echo "      the version contract (APP_VERSION build arg / OCI version label) is broken for ${component}" >&2
        baked_wrong+=("${component} reports '${baked:-<empty>}'")
        status=fail
    else
        echo -e "${GREEN}PASS  ${component} image reports ${baked}${NC}" >&2
    fi
done < <(./scripts/build/docker-build-push.sh list-platforms)

if ((${#baked_wrong[@]})); then
    record baked-version-host-leg fail "${baked_wrong[*]}" \
        "rebuild with --build-arg APP_VERSION=$VERSION (backend) or the OCI version label (engine) — see build_identity_labels"
elif ((baked_checked == 0)); then
    # No backend-derived component had a host-arch leg to run. That is COULD NOT CHECK for
    # the baked-version contract, not a pass: the whole point of this assertion is that an
    # image reporting "unknown" must never ship (issue #411).
    record baked-version-host-leg not-measured \
        "no backend-derived component declares a ${HOST_PLATFORM} leg" \
        "build on a host matching one of the declared platforms, or check it after publish"
    status=fail
else
    record baked-version-host-leg pass "$baked_checked image(s) report $VERSION"
fi

# warn severity, matching today's behaviour: a component with no host-arch leg prints SKIP and
# the stage passes, because `docker run` cannot execute a foreign architecture. Recording it
# makes the gap visible in criteria[] rather than only in a SKIP line nobody greps.
if ((${#no_host_leg[@]})); then
    record host-arch-leg-present not-measured \
        "not run-checked on this host: ${no_host_leg[*]}" \
        "80-publish.sh verifies those legs' platform and size equivalence after publish"
else
    record host-arch-leg-present pass
fi

# Both halves of the contract. Reachable on every path that gets here.
criteria_assert_all_checked

if [[ "$JSON_OUT" == "true" ]]; then
    artifacts="{"
    first=true
    for component in "${!baked_by_component[@]}"; do
        [[ "$first" == true ]] || artifacts+=","
        first=false
        artifacts+="\"${component}_baked_version\":\"${baked_by_component[$component]}\""
    done
    artifacts+="}"
    printf '{"stage":"build","version":"%s","status":"%s","artifacts":%s,"criteria":[%s],"next":%s}\n' \
        "$VERSION" "$status" "$artifacts" "$(criteria_json)" \
        "$([[ "$status" == pass ]] && echo '["test"]' || echo '["fix the build-arg contract and rebuild"]')"
fi

[[ "$status" == pass ]] || exit 1
exit 0
