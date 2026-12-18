#!/bin/bash
# Sourced by scripts/build/docker-build-push.sh: the per-component capability and platform tables.

# --- Per-component platform + capability table (issue #680) -----------------
#
# Capability lives in the REPOSITORY (opentranscribe-backend is CUDA,
# opentranscribe-backend-lite is CPU), and is RESTATED in the tag as the
# `-<cap>-<arch>` leg (e.g. v0.5.0-cuda-amd64, v0.5.0-cpu-arm64). The vX.Y.Z tag
# on each repo is a multi-arch INDEX assembled from that repo's own legs only —
# never mixed across repos/capabilities.
#
# v0.5.0 ships exactly THREE artifacts: backend cuda-amd64, lite cpu-amd64,
# lite cpu-arm64. A `cuda-arm64` backend leg is RESERVED in this table (empty
# platform list) but not built — diar-native publishes no CUDA arm64 artifact
# (see backend/Dockerfile.prod's diar-native-bin-arm64 stage).
#
# `frontend` and `docs` carry no GPU/CPU capability distinction, so their
# "capability" is the literal string `multiarch` and they get no `-<cap>-<arch>`
# leg tags — they keep the historical single multi-platform `buildx build --push`
# under one tag, exactly as before this table existed.
# shellcheck disable=SC2034  # read by docker-build-push.sh, which sources this file
declare -A COMPONENT_CAPABILITY=(
    [backend]="cuda"
    [lite]="cpu"
    [frontend]="multiarch"
    [docs]="multiarch"
    [engine]="cuda"
    ["engine-lite"]="cpu"
    ["engine-rtx40"]="cuda"
    ["engine-rtx50"]="cuda"
    ["engine-sm90"]="cuda"
    ["engine-sm75"]="cuda"
)
# shellcheck disable=SC2034  # read by docker-build-push.sh, which sources this file
declare -A COMPONENT_PLATFORMS=(
    [backend]="linux/amd64"
    [lite]="linux/amd64,linux/arm64"
    [frontend]="linux/amd64,linux/arm64"
    [docs]="linux/amd64,linux/arm64"
    [engine]="linux/amd64"
    ["engine-lite"]="linux/amd64,linux/arm64"
    ["engine-rtx40"]="linux/amd64"
    ["engine-rtx50"]="linux/amd64"
    ["engine-sm90"]="linux/amd64"
    ["engine-sm75"]="linux/amd64"
)

# --- The engine's image legs (one Dockerfile, a build argument per leg) ---------
#
# Every engine component is built from engine/Dockerfile.prod; what differs is the cargo feature
# list (ENGINE_FEATURES) and the Dockerfile stage (ENGINE_TARGET). `engine` is the sm_80-tier
# CUDA image the stack has always shipped (speakrs `cuda-rtx30`, which also runs Ada); `engine-lite`
# is the CPU image for lite mode and arm64 hosts (no CUDA libraries, `runtime-cpu`); the four
# per-family images select speakrs' PTX tier for that family. Each component is its own repository,
# `opentranscribe-<component>`, because one repository's index cannot span two images of the same
# platform. `rtx40` and `sm90` resolve to the same speakrs tiers as `engine`: their features exist
# so an image can be named for the card, and they are "built, not run" in the release notes.
# shellcheck disable=SC2034  # read by docker-build-push.sh and its tests
ENGINE_COMPONENTS=(engine engine-lite engine-rtx40 engine-rtx50 engine-sm90 engine-sm75)
# shellcheck disable=SC2034 # read by docker-build-push.sh, which sources this file
declare -A ENGINE_FEATURES_FOR=(
    [engine]="cuda-rtx30,cpu"
    ["engine-lite"]="cpu"
    ["engine-rtx40"]="cuda-rtx40,cpu"
    ["engine-rtx50"]="cuda-rtx50,cpu"
    ["engine-sm90"]="cuda-sm90,cpu"
    ["engine-sm75"]="cuda-rtx20,cpu"
)
# shellcheck disable=SC2034 # read by docker-build-push.sh, which sources this file
declare -A ENGINE_TARGET_FOR=(
    [engine]="runtime"
    ["engine-lite"]="runtime-cpu"
    ["engine-rtx40"]="runtime"
    ["engine-rtx50"]="runtime"
    ["engine-sm90"]="runtime"
    ["engine-sm75"]="runtime"
)

# True when $1 names an engine image component.
is_engine_component() {
    local c
    for c in "${ENGINE_COMPONENTS[@]}"; do
        [ "$c" = "$1" ] && return 0
    done
    return 1
}
