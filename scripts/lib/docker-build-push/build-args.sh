#!/usr/bin/env bash
# buildx argument builders: registry cache, output flag, tags, identity args, leg-tag index assembly, build announcement.
# Sourced by scripts/build/docker-build-push.sh, never run on its own.

# BuildKit registry cache arguments — OPT-IN, default off.
#
# THE PROBLEM THIS ADDRESSES (and its exact limits)
#
# `40-build.sh` builds every declared leg on the LOCAL builder (`--load`); `80-publish.sh`
# then rebuilds the same amd64 legs from the same tree on `opentranscribe-multiarch`. Two
# distinct docker-container builders means two distinct BuildKit caches, and no
# `--cache-from`/`--cache-to` appeared anywhere in this script — `CACHE_FLAG` only ever
# takes the values "" and `--no-cache`. So the publish stage repeats the build stage's work
# from scratch every release, and a recreated builder starts cold.
#
# ⚠️ DEFAULT OFF, AND `--cache-to` IS PUSH-MODE ONLY. `type=registry` cache WRITES a
# `<repo>:buildcache-<scope>` tag to Docker Hub. `BUILD_MODE=local` exists precisely so a
# stage can build "publishing nothing" (40-build.sh's first line says so, and the whole
# scan-before-publish ordering rests on it), so local mode gets `--cache-from` only — a
# read. Nothing here forces the remote builder either: `50-scan.sh` needs the image in the
# LOCAL daemon (`docker image inspect`), which a remote-builder `--load` would not provide.
#
# Turning it ON is deliberate and measurable: `BUILD_CACHE_REGISTRY=true`. Left off until
# someone measures a second build of an unchanged tree on a recreated builder — a cache
# that is never hit costs a registry round-trip per build and buys nothing.
#
# Scope is the platform set, not "the component": a cache manifest describes the platforms
# it was written for, and one build per leg must not overwrite the sibling leg's cache.
#
# Args: $1 repo · $2 platform string ("linux/amd64" or "linux/amd64,linux/arm64")
build_cache_args() {
    local repo="$1" platforms="$2"
    [ "${BUILD_CACHE_REGISTRY}" = "true" ] || return 0
    [ -n "${platforms}" ] || return 0

    local scope="${platforms//linux\//}"
    scope="${scope//,/-}"
    local ref="${repo}:buildcache-${scope}"

    printf '%s\n' "--cache-from" "type=registry,ref=${ref}"
    if [ "${BUILD_MODE}" != "local" ]; then
        printf '%s\n' "--cache-to" "type=registry,ref=${ref},mode=max"
    fi
}

# --load (keep it here) vs --push (send it to Docker Hub).
build_output_flag() {
    if [ "${BUILD_MODE}" = "local" ]; then
        echo "--load"
    else
        echo "--push"
    fi
}

# Tag arguments for a repo with NO per-arch capability legs (frontend, docs):
# always :vX.Y.Z, plus :latest unless the caller is going to move :latest by
# digest afterwards. This is the historical single multi-platform-build/single-tag
# shape, unchanged by the #680 capability-tag grammar.
#
# ⚠️ IN LOCAL MODE THE BARE TAG IS AMBIGUOUS, so a per-arch alias is added beside it.
#
# `--load` cannot export a multi-arch manifest, so `40-build.sh` builds one leg per
# declared platform — one `docker-build-push.sh` invocation each, with an explicit
# `PLATFORMS=<one arch>`. For frontend/docs that meant every leg wrote the SAME
# `repo:vX.Y.Z` tag, so the tag ended up on whichever leg was built LAST. The platform
# table lists amd64 before arm64, therefore `opentranscribe-frontend:vX.Y.Z`,
# `opentranscribe-docs:vX.Y.Z` (and, via build_one_leg's own bare-tag alias,
# `opentranscribe-backend-lite:vX.Y.Z`) all ended up ARM64 on this amd64 host. That is not a
# speed problem, it is a correctness one: `security-scan.sh`'s local resolution had no leg
# tag to fall back to for frontend/docs and dropped through to a Hub pull of a tag that is
# not published yet (COULD NOT SCAN), and `test-fresh-install.sh` / `test-lite-mode.sh`
# reuse exactly this bare tag, so both rehearsals would run a foreign-architecture image
# under QEMU or die with `exec format error`.
#
# `build_one_leg` already solved this for capability-bearing components: it writes an
# unambiguous `repo:vX.Y.Z-<cap>-<arch>` leg tag as well. This gives frontend/docs the same
# thing (`-multiarch-<arch>`, since that IS their declared capability), which is what
# `resolve_platform_image`'s existing `repo:${tag}-*` leg search then finds. `40-build.sh`
# re-points the bare tag at the HOST leg as its last step and asserts the architecture.
#
# Local mode only. In push mode a single multi-platform build produces one index under the
# bare tag and there is no per-arch artefact for such an alias to name.
#
# Args: $1 repo · $2 component (optional; needed only to derive the local leg alias)
build_tag_args() {
    local repo="$1" component="${2:-}"
    local args=("--tag" "${repo}:${VERSION_FULL}")
    if [ "${PUSH_LATEST}" = "true" ]; then
        args+=("--tag" "${repo}:latest")
    fi
    if [ "${BUILD_MODE}" = "local" ] && [ -n "${component}" ]; then
        # assert_local_mode_is_single_platform() guarantees one platform here; the `%%,*`
        # is belt-and-braces so a future caller cannot produce a leg tag naming two arches.
        local arch
        arch="$(build_platforms "${component}")"
        arch="${arch%%,*}"
        if [ -n "${arch}" ]; then
            args+=("--tag" "$(build_leg_tag "${repo}" "${COMPONENT_CAPABILITY[${component}]}" "${arch#linux/}")")
        fi
    fi
    printf '%s\n' "${args[@]}"
}

# The single-arch LEG tag for a capability-bearing component (backend, lite):
# repo:vX.Y.Z-<cap>-<arch>. Never carries :latest — :latest only
# ever moves on the ASSEMBLED INDEX (assemble_capability_index below), so it is
# always a multi-platform manifest, never accidentally a single-arch one.
build_leg_tag() {
    local repo="$1" cap="$2" arch="$3"
    echo "${repo}:${VERSION_FULL}-${cap}-${arch}"
}

# Assemble the vX.Y.Z (and, unless PUSH_LATEST=false, :latest) index for a
# capability-bearing repo from the leg tags that were just pushed, using
# `buildx imagetools create` — a manifest-list copy by digest, so the index
# provably contains exactly those legs and nothing rebuilt or re-pushed.
# Never call this with legs from more than one repo/capability: mixing a CUDA
# backend leg into the lite index (or vice versa) is exactly the class of bug
# issue #680 exists to prevent.
assemble_capability_index() {
    local repo="$1"
    shift
    local legs=("$@")

    if [ "${DRY_RUN}" = "true" ]; then
        print_info "DRY_RUN=true — not assembling ${repo}:${VERSION_FULL}"
        return 0
    fi
    if [ "${BUILD_MODE}" = "local" ]; then
        print_info "local mode — skipping index assembly for ${repo} (nothing was pushed to assemble from)"
        return 0
    fi
    if [ ${#legs[@]} -eq 0 ]; then
        print_error "assemble_capability_index: no legs given for ${repo}"
        return 1
    fi

    print_info "Assembling ${repo}:${VERSION_FULL} from: ${legs[*]}"
    docker buildx imagetools create --tag "${repo}:${VERSION_FULL}" "${legs[@]}"

    if [ "${PUSH_LATEST}" = "true" ]; then
        print_info "Assembling ${repo}:latest from: ${legs[*]}"
        docker buildx imagetools create --tag "${repo}:latest" "${legs[@]}"
    fi
}

# Build args for the BACKEND only. backend/Dockerfile.prod declares all three;
# they are the sole source of build identity inside the image, because the build
# context is ./backend and the repo-root VERSION file is therefore absent.
#
# Deliberately NOT applied to the frontend: frontend/Dockerfile.prod declares only
# ARG GIT_SHA, so APP_VERSION and BUILD_TIME would be silent no-ops there. The frontend
# takes its version from frontend/package.json at build time via vite's __APP_VERSION__
# define; see build_frontend_identity_args below for the one arg it does take.
#
# APT_SECURITY_REFRESH is NOT build identity — it is a deliberate cache key for the
# runtime `apt-get upgrade` layer in Dockerfile.prod/.lite. Docker caches a RUN by its
# command string, so without a changing ARG that layer is built once and reused
# forever, and the image keeps shipping whatever Debian had published that day. The
# v0.5.0 scan measured the cost: 16 CRITICAL in backend-amd64 and 19 in lite-arm64,
# 15 of 16 fixable and every one an OS package.
#
# Keyed to the DATE, not the commit or the second: a per-commit value would re-run
# apt on every build (slow, and pointlessly non-reproducible within a day), while a
# date gives at most one refresh per day and makes two builds on the same day
# byte-comparable. OT_APT_SECURITY_REFRESH overrides it when a specific day's package
# set needs reproducing.
build_backend_identity_args() {
    printf '%s\n' \
        "--build-arg" "APP_VERSION=${VERSION_FULL}" \
        "--build-arg" "GIT_SHA=${COMMIT_SHA}" \
        "--build-arg" "BUILD_TIME=${BUILD_TIME}" \
        "--build-arg" "APT_SECURITY_REFRESH=${OT_APT_SECURITY_REFRESH:-$(date -u +%Y-%m-%d)}"
}

# Build args for the FRONTEND: only the commit. The About modal compares it against the
# backend's git_sha so a stale tab is detected even when the server is a dev-<sha> image
# (issue #1273). Same variable the backend gets, so the two sides of one release always
# name the same commit.
build_frontend_identity_args() {
    printf '%s\n' "--build-arg" "GIT_SHA=${COMMIT_SHA}"
    printf '%s\n' "--build-arg" "APK_SECURITY_REFRESH=${OT_APK_SECURITY_REFRESH:-$(date -u +%Y-%m-%d)}"
}

# Announce what a build is about to do. Under DRY_RUN the legs print `bake --print` instead of building.
build_announce() {
    local what="$1" component="$2"
    print_info "${what}: mode=${BUILD_MODE} platforms=$(build_platforms "${component}") version=${VERSION_FULL}"
    if [ "${BUILD_MODE}" = "local" ]; then
        print_info "  local mode — loading into the local daemon, pushing NOTHING"
    fi
    if [ "${DRY_RUN}" = "true" ]; then
        print_warning "  DRY_RUN=true — printing the resolved Bake definition (bake --print), not building"
    fi
    return 0
}
