#!/bin/bash
# Sourced by guardrails.sh. How a release-test scenario finds ITS OWN stack and proves the images it
# runs are this checkout's (STACK_TARGETING_PLAN P4, R6-R8). Needs REPO_ROOT and TEST_SCENARIO.

# The compose project the scenario's stack runs under: lite pins its own `ot-reltest-lite`; fresh
# install and upgrade use the installer's stock `opentranscribe` (TEST_PROJECT_NAME is only a label
# namespace there, not a compose project).
if [[ "${TEST_SCENARIO:-}" == "lite-mode" ]]; then
    GR_SCENARIO_PROJECT="${GR_SCENARIO_PROJECT:-${TEST_PROJECT_NAME:?}}"
else
    GR_SCENARIO_PROJECT="${GR_SCENARIO_PROJECT:-opentranscribe}"
fi
export GR_SCENARIO_PROJECT
# shellcheck source=scripts/release-tests/lib/stack-evidence.sh
source "$(dirname "${BASH_SOURCE[0]}")/stack-evidence.sh"

# gr_assert_release_images_are_the_code_under_test TAG SUFFIX...
#   One gr_assert_image_is_the_code_under_test per image the scenario runs, for HEAD. A scenario
#   that checked only the backend rehearsed a stale frontend or docs image as "this release"
#   (STACK_TARGETING_PLAN R6-R8). SUFFIX is the repo's image name after `opentranscribe-`
#   (backend, backend-lite, frontend, docs). Call before `up`.
gr_assert_release_images_are_the_code_under_test() {
    local tag="$1" suffix head; shift
    head="$(git -C "$REPO_ROOT" rev-parse HEAD 2>/dev/null || true)"
    for suffix in "$@"; do
        gr_assert_image_is_the_code_under_test "davidamacey/opentranscribe-${suffix}:${tag}" "$head"
    done
    gr_assert_release_images_are_the_build_legs "$tag" "$@"
}

# gr_host_platform: the daemon's os/arch, the platform 40-build.sh builds the host legs for.
gr_host_platform() {
    docker version --format '{{.Server.Os}}/{{.Server.Arch}}' 2>/dev/null ||
        gr_die "cannot ask the docker daemon for its platform (docker version)"
}

# _gr_build_component REPO: the build component whose repository is REPO, from the table
# 40-build.sh reads (scripts/security/security-scan.sh list-repos), so no second mapping can drift.
_gr_build_component() {
    local repo="$1" component listed
    while IFS=$'\t' read -r component listed; do
        [[ "$listed" == "$repo" ]] && {
            printf '%s\n' "$component"; return 0
        }
    done < <("$REPO_ROOT/scripts/security/security-scan.sh" list-repos)
    return 1
}

# gr_build_missing_release_images TAG SUFFIX...
#   Builds each davidamacey/opentranscribe-SUFFIX:TAG this host lacks through the ONE build entry,
#   with the arguments 40-build.sh's build_leg passes for the host leg: scripts/build/docker-build-push.sh
#   runs the Bake target of scripts/build/docker-bake.hcl (docs.docker.com/build/bake/). Never a hand
#   `docker build`: that was a second build definition whose args, target and labels could drift
#   from the release's, and it compiled the engine again by another route (RH-5). In local mode the
#   entry tags repo:TAG plus the host leg tag and stamps org.opencontainers.image.revision, which
#   gr_assert_image_is_the_code_under_test reads.
gr_build_missing_release_images() {
    local tag="$1" suffix image component platform=""; shift
    for suffix in "$@"; do
        image="davidamacey/opentranscribe-${suffix}:${tag}"
        if docker image inspect "$image" >/dev/null 2>&1; then
            gr_ok "$image already present"
            continue
        fi
        component="$(_gr_build_component "davidamacey/opentranscribe-${suffix}")" ||
            gr_die "no build component produces davidamacey/opentranscribe-${suffix} (scripts/security/security-scan.sh list-repos)"
        [[ -n "$platform" ]] || platform="$(gr_host_platform)"
        gr_log "$image is missing: building the ${component} ${platform} leg with scripts/build/docker-build-push.sh"
        (cd "$REPO_ROOT" && PLATFORMS="$platform" BUILD_MODE=local PUSH_LATEST=false \
            SKIP_SECURITY_SCAN=true VERSION="$tag" ./scripts/build/docker-build-push.sh "$component") ||
            gr_die "building $image failed (scripts/build/docker-build-push.sh $component)"
        docker image inspect "$image" >/dev/null 2>&1 ||
            gr_die "scripts/build/docker-build-push.sh $component exited 0 but left no $image"
    done
}

# gr_assert_release_images_are_the_build_legs TAG SUFFIX...
#   When the build stage recorded this version (.release/TAG/legs.tsv: component, repo, platform, leg
#   tag, image ID), each image the scenario runs must BE the host leg recorded there, by image ID:
#   scan examined those bytes and publish pushes them, so rehearsing anything else proves nothing
#   about the release. With no record (a scenario run on its own) it says so; the revision check
#   above still decides.
gr_assert_release_images_are_the_build_legs() {
    local tag="$1" legs suffix repo platform want have; shift
    legs="${OT_LEGS_FILE:-$REPO_ROOT/.release/${tag}/legs.tsv}"
    if [[ ! -s "$legs" ]]; then
        gr_log "no build-stage record ($legs): image IDs not compared with the built legs"
        return 0
    fi
    platform="$(gr_host_platform)"
    for suffix in "$@"; do
        repo="davidamacey/opentranscribe-${suffix}"
        want="$(awk -F'\t' -v r="$repo" -v p="$platform" '$2 == r && $3 == p { id = $5 } END { print id }' "$legs")"
        [[ -n "$want" ]] || gr_die "$legs has no ${platform} leg of $repo, so ${repo}:${tag} cannot be shown to be what the build stage built"
        have="$(docker image inspect "${repo}:${tag}" --format '{{.Id}}' 2>/dev/null || true)"
        [[ "$have" == "$want" ]] ||
            gr_die "${repo}:${tag} is ${have:-<missing>}, not the ${platform} leg $want recorded in $legs.
           Re-run the build stage (./scripts/release/release.sh build ${tag}) instead of rehearsing another image."
        gr_ok "${repo}:${tag} is the built ${platform} leg (${want:7:12})"
    done
}

# gr_service_container SERVICE
#   The running container of SERVICE in the scenario's own compose project (label match, never a
#   `opentranscribe-<svc>` name: that name is the stock stack's whichever project owns it).
#   Prints "" when none runs.
gr_service_container() {
    local out rc=0
    out="$(python3 "${REPO_ROOT:?}/scripts/lib/stack_target.py" container "${1:?service}" \
        --project "${GR_SCENARIO_PROJECT:?GR_SCENARIO_PROJECT unset}" --no-banner 2>/dev/null)" || rc=$?
    ((rc == 0)) && printf '%s\n' "$out"
    return 0
}
