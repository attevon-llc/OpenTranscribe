#!/bin/bash
# Sourced by scripts/build/docker-build-push.sh and scripts/engine/engine-image-build.sh: the
# per-component capability, platform and engine-leg tables, read from the Bake file.
#
# scripts/build/docker-bake.hcl is the single home of the component table (plan 11, CTR-4 step 3).
# `docker buildx bake --print` evaluates it without a daemon (Bake reference, "--print":
# https://docs.docker.com/reference/cli/docker/buildx/bake/#print); the JSON is parsed with jq.
#
# Capability lives in the REPOSITORY (opentranscribe-backend is CUDA, opentranscribe-backend-lite is
# CPU) and is RESTATED in the tag as the `-<cap>-<arch>` leg (v0.5.0-cuda-amd64). The vX.Y.Z tag on
# each repo is a multi-arch INDEX assembled from that repo's own legs only, never mixed across
# repos/capabilities. `frontend` and `docs` have no GPU/CPU split: their capability is the literal
# `multiarch` and they keep one multi-platform `buildx build --push` under one tag. A `cuda-arm64`
# backend leg is reserved (no platform listed in the Bake file) because diar-native publishes no
# CUDA arm64 artifact (backend/Dockerfile.prod, diar-native-bin-arm64 stage).
#
# The engine legs share engine/Dockerfile.prod; what differs is the cargo feature list
# (args.ENGINE_FEATURES) and the Dockerfile stage (`target`). Each is its own repository,
# `opentranscribe-<component>`, because one repository's index cannot span two images of the same
# platform. Bake names the matrix legs in an implicit group `engines`, in matrix order.

_COMPONENT_BAKE_FILE="$(cd "$(dirname "${BASH_SOURCE[0]}")/../build" && pwd)/docker-bake.hcl"

# Fill the five tables from `bake --print`. Exit 3 (with the install line) when the buildx plugin
# is missing: a stale or guessed table would build the wrong set of images.
load_component_table() {
    local printed
    if ! docker buildx version >/dev/null 2>&1; then
        echo "component table: the docker buildx plugin is missing; install docker-buildx-plugin" \
            "(https://docs.docker.com/build/concepts/overview/#install-buildx)" >&2
        exit 3
    fi
    if ! printed="$(docker buildx bake -f "${_COMPONENT_BAKE_FILE}" --print 2>/dev/null)" || [ -z "${printed}" ]; then
        echo "component table: 'docker buildx bake -f ${_COMPONENT_BAKE_FILE} --print' failed" >&2
        exit 3
    fi

    # `read` with a tab IFS collapses empty fields, so an absent value is written as `-`.
    local name capability platforms features target
    while IFS=$'\t' read -r name capability platforms features target; do
        COMPONENT_CAPABILITY["${name}"]="${capability}"
        COMPONENT_PLATFORMS["${name}"]="${platforms}"
        [ "${features}" != "-" ] || continue
        ENGINE_FEATURES_FOR["${name}"]="${features}"
        ENGINE_TARGET_FOR["${name}"]="${target}"
    done < <(jq -r '.target | to_entries[]
        | [.key, (.value.labels["org.opentranscribe.capability"] // ""),
           (.value.platforms | join(",")), (.value.args.ENGINE_FEATURES // "-"), (.value.target // "-")]
        | @tsv' <<<"${printed}")
    mapfile -t ENGINE_COMPONENTS < <(jq -r '.group.engines.targets[]' <<<"${printed}")
}

# shellcheck disable=SC2034  # read by docker-build-push.sh, engine-image-build.sh and their tests
declare -A COMPONENT_CAPABILITY=() COMPONENT_PLATFORMS=() ENGINE_FEATURES_FOR=() ENGINE_TARGET_FOR=()
# shellcheck disable=SC2034  # read by docker-build-push.sh and engine-image-build.sh
ENGINE_COMPONENTS=()
load_component_table

# True when $1 names an engine image component.
is_engine_component() {
    local c
    for c in "${ENGINE_COMPONENTS[@]}"; do
        [ "$c" = "$1" ] && return 0
    done
    return 1
}
