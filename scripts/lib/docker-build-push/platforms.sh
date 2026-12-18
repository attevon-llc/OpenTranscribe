#!/usr/bin/env bash
# Platform selection: the platform-table check, list-platforms, effective and per-component platform lists.
# Sourced by scripts/build/docker-build-push.sh, never run on its own.

# The COMPONENT_PLATFORMS/COMPONENT_CAPABILITY table's key set must exactly
# equal security-scan.sh's scannable-component list — the same drift #681
# guarded against (a component nobody scans) has a mirror-image failure here
# (a component nobody knows the platforms for). Checked eagerly, once, so a
# component added to one table and forgotten in the other is a loud failure
# rather than a component silently built with an empty platform list.
assert_platform_table_matches_scan_components() {
    if [ ! -f "./scripts/security/security-scan.sh" ]; then
        print_error "scripts/security/security-scan.sh is missing — cannot verify the platform table"
        return 1
    fi

    local scan_known=()
    mapfile -t scan_known < <(./scripts/security/security-scan.sh list-components 2>/dev/null | sort)
    local table_known=()
    mapfile -t table_known < <(printf '%s\n' "${!COMPONENT_PLATFORMS[@]}" | sort)

    if [ "${scan_known[*]}" != "${table_known[*]}" ]; then
        print_error "COMPONENT_PLATFORMS key set != security-scan.sh list-components"
        print_error "  security-scan.sh: ${scan_known[*]}"
        print_error "  docker-build-push.sh table: ${table_known[*]}"
        return 1
    fi
    return 0
}

# component<TAB>capability<TAB>platforms, one per line, sorted by component.
# The single home for "what does this script build, in what capability, for
# which architectures" — mirrors `list-components` in security-scan.sh.
list_platforms() {
    local component
    for component in $(printf '%s\n' "${!COMPONENT_PLATFORMS[@]}" | sort); do
        printf '%s\t%s\t%s\n' \
            "${component}" \
            "${COMPONENT_CAPABILITY[${component}]}" \
            "${COMPONENT_PLATFORMS[${component}]}"
    done
}

# The union of platforms that will actually be touched by a given BUILD_TARGET,
# used ONLY for the QEMU-emulation advisory messages (never for build dispatch
# itself — each build_* function asks build_platforms() for its OWN component).
effective_platforms_for_target() {
    local target="$1"
    local components=()
    case "${target}" in
        backend | lite | frontend | docs | engine | engine-*) components=("${target}") ;;
        all | auto) components=(backend lite frontend docs "${ENGINE_COMPONENTS[@]}") ;;
        *) return 0 ;;
    esac
    local component seen=""
    for component in "${components[@]}"; do
        seen="${seen},$(build_platforms "${component}")"
    done
    echo "${seen}"
}

# Platforms for this run, keyed by component. Local mode is SINGLE-arch —
# `--load` cannot export a multi-arch manifest into an image store — but it is no
# longer forced to the HOST arch: an explicit single-platform PLATFORMS override
# selects which one. PLATFORMS otherwise behaves as before (an override applied to
# every component); with it unset, each component's COMPONENT_PLATFORMS entry wins.
#
# Why local mode had to grow a cross-arch case (issue #667): with it host-only, the
# ONLY way to obtain an arm64 leg was `buildx --push`, i.e. the first time anyone
# could inspect an arm64 artifact was after it was already on Docker Hub under a
# moving tag. That is precisely how #680 happened — a CPU-only arm64 backend shipped
# under the CUDA repo's :latest and was found by users, not by the pipeline. The lite
# image is the first component whose arm64 leg is load-bearing rather than incidental,
# so "validated after publish" is not good enough for it.
#
# ⚠️ Cross-arch here means the RIGHT BUILDER, not QEMU-by-accident. Two ways to get a
# real arm64 leg, both --load, neither pushing anything:
#   DOCKER_CONTEXT=remote-arm64 BUILD_MODE=local ./scripts/build/docker-build-push.sh lite
#   PLATFORMS=linux/arm64 BUILD_MODE=local USE_REMOTE_BUILDER=true ./scripts/…  lite
# The first loads into the native arm64 daemon, so the image can actually be RUN there;
# the second loads an arm64 image into the local amd64 daemon, which can be inspected
# (`docker image inspect --format '{{.Architecture}}'`) but not executed. Prefer the
# first — a build that exits 0 proves less than you think. BuildKit does NOT reject a
# wrong-arch base: a --platform linux/arm64 build over an amd64-only base exits 0 with
# only an InvalidBaseImagePlatform *warning* and COPY --from still succeeds, shipping an
# amd64 ELF in an "arm64" image that dies at runtime with `exec format error`. Verify the
# binary, never the exit code.
build_platforms() {
    local component="$1"
    if [ "${BUILD_MODE}" = "local" ]; then
        # An explicit override picks the arch; otherwise follow the daemon we are
        # pointed at, which is what makes DOCKER_CONTEXT=remote-arm64 Just Work.
        if [ -n "${PLATFORMS}" ]; then
            echo "${PLATFORMS}"
        else
            docker version --format '{{.Server.Os}}/{{.Server.Arch}}' 2>/dev/null || echo "linux/amd64"
        fi
    elif [ -n "${PLATFORMS}" ]; then
        echo "${PLATFORMS}"
    else
        echo "${COMPONENT_PLATFORMS[${component}]:-}"
    fi
}

# BUILD_MODE=local + a comma-separated PLATFORMS is a misuse, not a build to attempt:
# `docker buildx --load` cannot export a multi-arch manifest, so buildx would fail deep
# into the run after paying for the builds. Checked once, up front, in main() — NOT
# inside build_platforms(), which is called from `$(...)` where a `return 1` only exits
# the subshell and leaves the caller with an empty platform string.
assert_local_mode_is_single_platform() {
    [ "${BUILD_MODE}" = "local" ] || return 0
    [[ "${PLATFORMS}" == *,* ]] || return 0
    print_error "BUILD_MODE=local with PLATFORMS='${PLATFORMS}' — --load cannot export a multi-arch manifest."
    print_info "  Name exactly ONE platform and run once per architecture, e.g.:"
    print_info "    PLATFORMS=linux/amd64 BUILD_MODE=local $0 ${BUILD_TARGET}"
    print_info "    PLATFORMS=linux/arm64 BUILD_MODE=local USE_REMOTE_BUILDER=true $0 ${BUILD_TARGET}"
    exit 2
}

# One platform per element, for components that build a leg per architecture.
build_platform_list() {
    local component="$1"
    build_platforms "${component}" | tr ',' '\n'
}
