#!/bin/bash
# Sourced by scripts/build/docker-build-push.sh: the per-component build functions (one architecture
# leg per call, then the index). They use the script's globals (BUILD_MODE, VERSION_FULL,
# COMPONENT_*, REPO_*) and helpers (build_announce, build_leg_tag, build_identity_labels, ...).
#
# Every build is a Bake target of scripts/build/docker-bake.hcl, which owns the
# context, Dockerfile, stage, fixed build args and platforms of each image. Shell adds only what
# changes per run: tags, platform, build identity, cache and the output. Leg tags, index assembly,
# signing and scans stay in shell.
# Docs: https://docs.docker.com/build/bake/reference/ ; --set overrides:
# https://docs.docker.com/build/bake/overrides/ ; matrix of the engine legs:
# https://docs.docker.com/build/bake/matrices/ .

_BAKE_FILE="scripts/build/docker-bake.hcl"

# shellcheck source=scripts/lib/ffmpeg-build-cache.sh
source "$(dirname "${BASH_SOURCE[0]}")/ffmpeg-build-cache.sh"

# Turn buildx-style words (the form build_identity_labels, build_cache_args, build_tag_args,
# build_backend_identity_args and engine-image-build.sh --print-build-args print) into Bake
# `--set <target>.<key>=<value>` overrides, one word per line on stdout.
# Args: $1 bake target · the rest: --tag --label --build-arg --build-context --target
# --cache-from --cache-to, each followed by its value.
bake_set_words() {
    local target="$1" flag key
    shift
    while [ $# -gt 0 ]; do
        flag="$1"
        case "${flag}" in
            --tag) key="tags" ;;
            --label) key="labels." ;;
            --build-arg) key="args." ;;
            --build-context) key="contexts." ;;
            --target) key="target" ;;
            --cache-from) key="cache-from" ;;
            --cache-to) key="cache-to" ;;
            *)
                print_error "bake_set_words: no Bake override for '${flag}'"
                return 1
                ;;
        esac
        [ $# -ge 2 ] || {
            print_error "bake_set_words: ${flag} needs a value"
            return 1
        }
        case "${key}" in
            *.) printf '%s\n' "--set" "${target}.${key}$2" ;;
            *) printf '%s\n' "--set" "${target}.${key}=$2" ;;
        esac
        shift 2
    done
}

# Run one Bake target for ONE platform: `bake --load|--push`, or `bake --print` under DRY_RUN
# (the resolved definition as JSON, no daemon, nothing built). Output goes to stderr so callers
# that return a tag on stdout stay clean.
# Args: $1 bake target · $2 platform · the rest: buildx-style words for bake_set_words.
bake_leg() {
    local target="$1" platform="$2"
    shift 2
    local set_args
    mapfile -t set_args < <(bake_set_words "${target}" "$@") || return 1

    # One --set per platform: a comma list would be a single (invalid) platform string in the definition.
    local cmd=(docker buildx bake -f "${_BAKE_FILE}" "${set_args[@]}") one_platform
    while IFS= read -r one_platform; do
        cmd+=(--set "${target}.platform=${one_platform}")
    done < <(tr ',' '\n' <<<"${platform}")
    if [ "${DRY_RUN}" = "true" ]; then
        cmd+=(--print)
    else
        [ -z "${CACHE_FLAG}" ] || cmd+=("${CACHE_FLAG}")
        cmd+=("$(build_output_flag)")
    fi
    "${cmd[@]}" "${target}" >&2
}

# Build one architecture LEG of a capability-bearing component (backend, lite)
# and tag it repo:vX.Y.Z-<cap>-<arch>. Returns the leg tag on stdout
# so callers can collect legs for assemble_capability_index. `local` mode
# --loads instead of --pushes, so imagetools (which reads from the registry)
# has nothing to assemble from — callers must skip assembly in that mode,
# which assemble_capability_index already does. Because that leaves NO
# repo:vX.Y.Z tag in the local daemon, local mode ALSO tags the single build
# repo:vX.Y.Z directly — this is what the release flow's 40-build.sh baked-
# version check (`docker run repo:VERSION`) depends on; local mode is single-
# platform by construction (build_platforms() collapses to the host arch), so
# there is exactly one leg and tagging it twice is unambiguous.
build_one_leg() {
    local component="$1" repo="$2" target="$3" arch="$4"
    shift 4
    local extra_words=("$@")

    local cap="${COMPONENT_CAPABILITY[${component}]}"
    local leg_tag
    leg_tag="$(build_leg_tag "${repo}" "${cap}" "${arch#linux/}")"

    local extra_tags=()
    if [ "${BUILD_MODE}" = "local" ]; then
        extra_tags=("--tag" "${repo}:${VERSION_FULL}")
    fi

    local identity_args cache_args ffmpeg_cache_args
    mapfile -t identity_args < <(build_identity_labels)
    mapfile -t cache_args < <(build_cache_args "${repo}" "${arch}")
    # The local ffmpeg cache (scripts/lib/ffmpeg-build-cache.sh): an import only, never an export.
    mapfile -t ffmpeg_cache_args < <(ffmpeg_cache_words "${component}")

    bake_leg "${target}" "${arch}" \
        "${identity_args[@]}" "${extra_words[@]}" \
        --tag "${leg_tag}" "${extra_tags[@]}" "${cache_args[@]}" "${ffmpeg_cache_args[@]}" || return 1

    echo "${leg_tag}"
}

# Function to build and push the full/CUDA backend (no scan - scan runs separately).
# v0.5.0 ships this as amd64-only (see backend/Dockerfile.prod); the cuda-arm64 leg
# is reserved in COMPONENT_PLATFORMS/COMPONENT_CAPABILITY but not built.
build_backend() {
    local component="backend"
    build_announce "Building backend image" "${component}" || return 0

    local identity_build_args
    mapfile -t identity_build_args < <(build_backend_identity_args)

    local legs=()
    local arch leg_tag
    while IFS= read -r arch; do
        [ -n "${arch}" ] || continue
        # Assign first: `legs+=("$(...)")` exits 0 whatever the substitution did, so a failed
        # docker build was reported "built" (the v0.6.0 lite arm64 leg).
        leg_tag="$(build_one_leg "${component}" "${REPO_BACKEND}" "backend" "${arch}" "${identity_build_args[@]}")" || return 1
        legs+=("${leg_tag}")
    done < <(build_platform_list "${component}")

    assemble_capability_index "${REPO_BACKEND}" "${legs[@]}"

    print_success "Backend image built (${BUILD_MODE} mode)"
    printf '%s\n' "${legs[@]}" | sed 's/^/  - /'
}

# Function to build and push the lite/CPU-only backend (no scan - scan runs separately).
build_backend_lite() {
    local component="lite"
    build_announce "Building lite backend image" "${component}" || return 0

    local identity_build_args
    mapfile -t identity_build_args < <(build_backend_identity_args)

    local legs=()
    local arch leg_tag
    while IFS= read -r arch; do
        [ -n "${arch}" ] || continue
        # Assign first: `legs+=("$(...)")` exits 0 whatever the substitution did, so a failed
        # docker build was reported "built" (the v0.6.0 lite arm64 leg).
        leg_tag="$(build_one_leg "${component}" "${REPO_BACKEND_LITE}" "lite" "${arch}" "${identity_build_args[@]}")" || return 1
        legs+=("${leg_tag}")
    done < <(build_platform_list "${component}")

    assemble_capability_index "${REPO_BACKEND_LITE}" "${legs[@]}"

    print_success "Lite backend image built (${BUILD_MODE} mode)"
    printf '%s\n' "${legs[@]}" | sed 's/^/  - /'
}

# Function to build and push one native engine image (no scan - scan runs separately). $1 is an
# engine component from ENGINE_COMPONENTS (default `engine`); each is its own repository
# (component_repo) with its own capability and platforms in COMPONENT_PLATFORMS, and the same
# leg/index scheme as the backend. The build arguments (patched-crate contexts,
# ENGINE_TARGET_CACHE_ID, ENGINE_BUILD_JOBS, the component's cargo features and Dockerfile stage)
# come from scripts/engine/engine-image-build.sh --component, so a published engine is built the way a
# local one is. The build context is the repository root (engine/Dockerfile.prod copies from it).
build_engine() {
    local component="${1:-engine}"
    local repo
    repo="$(component_repo "${component}")" || return 1
    build_announce "Building ${component} image" "${component}" || return 0

    local engine_build_args
    mapfile -t engine_build_args < <(./scripts/engine/engine-image-build.sh --component "${component}" --print-build-args) || return 1

    local legs=()
    local arch leg_tag
    while IFS= read -r arch; do
        [ -n "${arch}" ] || continue
        leg_tag="$(build_one_leg "${component}" "${repo}" "${component}" "${arch}" "${engine_build_args[@]}")" || return 1
        legs+=("${leg_tag}")
    done < <(build_platform_list "${component}")

    assemble_capability_index "${repo}" "${legs[@]}"

    print_success "${component} image built (${BUILD_MODE} mode)"
    printf '%s\n' "${legs[@]}" | sed 's/^/  - /'
}

# Function to build and push frontend (no scan - scan runs separately)
build_frontend() {
    local component="frontend"
    build_announce "Building frontend image" "${component}" || return 0

    local tag_args identity_args build_args cache_args
    mapfile -t tag_args < <(build_tag_args "${REPO_FRONTEND}" "${component}")
    mapfile -t identity_args < <(build_identity_labels)
    mapfile -t build_args < <(build_frontend_identity_args)
    mapfile -t cache_args < <(build_cache_args "${REPO_FRONTEND}" "$(build_platforms "${component}")")

    bake_leg frontend "$(build_platforms "${component}")" \
        "${build_args[@]}" "${identity_args[@]}" "${tag_args[@]}" "${cache_args[@]}" || return 1

    print_success "Frontend image built (${BUILD_MODE} mode)"
    printf '%s\n' "${tag_args[@]}" | grep -v '^--tag$' | sed 's/^/  - /'
}

# Function to build and push docs (nginx:alpine + Docusaurus static build)
build_docs() {
    local component="docs"
    build_announce "Building docs image" "${component}" || return 0

    local tag_args identity_args cache_args
    mapfile -t tag_args < <(build_tag_args "${REPO_DOCS}" "${component}")
    mapfile -t identity_args < <(build_identity_labels)
    mapfile -t cache_args < <(build_cache_args "${REPO_DOCS}" "$(build_platforms "${component}")")

    # OT_VERSION drives the homepage version badge (docs-site/Dockerfile.prod declares the ARG);
    # DOCS_BASE_URL (fixed, in docker-bake.hcl) keeps internal links correct when proxied at /docs/.
    bake_leg docs "$(build_platforms "${component}")" \
        --build-arg "OT_VERSION=${VERSION_FULL}" --build-arg "GIT_SHA=${COMMIT_SHA}" \
        --build-arg "APK_SECURITY_REFRESH=${OT_APK_SECURITY_REFRESH:-$(date -u +%Y-%m-%d)}" \
        "${identity_args[@]}" "${tag_args[@]}" "${cache_args[@]}" || return 1

    print_success "Docs image built (${BUILD_MODE} mode)"
    printf '%s\n' "${tag_args[@]}" | grep -v '^--tag$' | sed 's/^/  - /'
}
