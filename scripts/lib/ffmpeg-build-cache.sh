#!/bin/bash
# Sourced by scripts/lib/component-builds.sh, scripts/release/40-build.sh and scripts/build/ffmpeg-cache.sh:
# a local BuildKit cache directory that keeps the ffmpeg compile stages, so an image rebuild never
# recompiles ffmpeg (about 40 minutes) when its inputs are unchanged.
#
# Why a directory: the host's builds run on the `docker` driver, whose cache is garbage collected by
# the daemon (and shared with other projects), so a pruned cache meant a recompile. A `type=local`
# cache lives outside the docker root, is never reached by `docker builder prune`, and is imported by
# every leg that has an ffmpeg stage (Docker docs, "Cache storage backends": local). The `docker`
# driver can import it but not export it, so `seed` writes it from the `docker-container` builder.
# BuildKit keys every cached step by its content, so a stale or foreign directory can only miss; it
# can never put wrong bytes into an image. The key below only decides when `seed` has work to do.
# Never a registry cache (a registry export would publish): this is a directory on this host.
#
# Env: OT_BUILD_CACHE_DIR      root directory       default <main checkout>/.build-cache (git-ignored)
#      OT_BUILD_FFMPEG_CACHE   false = import nothing
#      OT_FFMPEG_CACHE_BUILDER container builder     default opentranscribe-builder

# Which cache a component imports: backend and lite share backend/Dockerfile.prod's ffmpeg-build
# stage, every engine image shares engine/Dockerfile.prod's ffmpeg stage; frontend and docs have none.
ffmpeg_cache_kind() {
    case "$1" in
        backend | lite) echo backend ;;
        engine | engine-*) echo engine ;;
        *) return 1 ;;
    esac
}

ffmpeg_cache_root() {
    local common
    if [ -n "${OT_BUILD_CACHE_DIR:-}" ]; then
        echo "${OT_BUILD_CACHE_DIR}"
        return 0
    fi
    # The main checkout's, so every worktree shares one cache (the key is content, not a path).
    common="$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null)" || return 1
    echo "$(dirname "${common}")/.build-cache"
}

# ffmpeg_cache_dir <backend|engine>
ffmpeg_cache_dir() {
    local root
    root="$(ffmpeg_cache_root)" || return 1
    echo "${root}/ffmpeg-$1"
}

# Hash of what the ffmpeg stages are made of: the one build script and both stages' Dockerfile lines.
ffmpeg_cache_key() {
    {
        cat backend/docker/ffmpeg.sh
        sed -n '/AS ffmpeg-build$/,/^RUN ot-ffmpeg build backend$/p' backend/Dockerfile.prod
        sed -n '/AS ffmpeg-deps$/,/^RUN ot-ffmpeg build engine$/p' engine/Dockerfile.prod
    } | sha256sum | cut -c1-16
}

# ffmpeg_cache_ready <backend|engine>: the directory holds an exported cache.
ffmpeg_cache_ready() {
    local dir
    dir="$(ffmpeg_cache_dir "$1")" || return 1
    [ -f "${dir}/index.json" ]
}

# ffmpeg_cache_current <backend|engine>: ready AND seeded from the current inputs.
ffmpeg_cache_current() {
    local dir
    ffmpeg_cache_ready "$1" || return 1
    dir="$(ffmpeg_cache_dir "$1")"
    [ "$(cat "${dir}/.key" 2>/dev/null)" = "$(ffmpeg_cache_key)" ]
}

# ffmpeg_cache_words <component>: the buildx words (one per line) that import the cache; nothing
# when the component has no ffmpeg stage, the cache is off or the directory is empty.
ffmpeg_cache_words() {
    local kind dir
    [ "${OT_BUILD_FFMPEG_CACHE:-true}" = "true" ] || return 0
    kind="$(ffmpeg_cache_kind "$1")" || return 0
    ffmpeg_cache_ready "${kind}" || return 0
    dir="$(ffmpeg_cache_dir "${kind}")"
    printf '%s\n' "--cache-from" "type=local,src=${dir}"
}

# _ffmpeg_cache_seed_one <backend|engine> <builder> <platform>: export one stage's cache to a new
# directory (importing the old one first), then swap it in. The key marker is written last.
_ffmpeg_cache_seed_one() {
    local kind="$1" builder="$2" platform="$3" dir new old file target context from=()
    dir="$(ffmpeg_cache_dir "${kind}")" || return 1
    new="${dir}.new"
    old="${dir}.old"
    case "${kind}" in
        backend) file="backend/Dockerfile.prod" target="ffmpeg-build" context="backend" ;;
        engine) file="engine/Dockerfile.prod" target="ffmpeg" context="." ;;
    esac
    mkdir -p "$(dirname "${dir}")" || return 1
    rm -rf -- "${new}" "${old}"
    ! ffmpeg_cache_ready "${kind}" || from=(--cache-from "type=local,src=${dir}")
    if ! BUILDX_BUILDER="${builder}" docker buildx build -f "${file}" --target "${target}" \
        --platform "${platform}" ${from[@]+"${from[@]}"} \
        --cache-to "type=local,dest=${new},mode=max" --output type=cacheonly "${context}" ||
        [ ! -f "${new}/index.json" ]; then
        rm -rf -- "${new}"
        return 1
    fi
    ! [ -e "${dir}" ] || mv "${dir}" "${old}" || return 1
    mv "${new}" "${dir}" || return 1
    ffmpeg_cache_key >"${dir}/.key"
    rm -rf -- "${old}"
}

# ffmpeg_cache_seed: (re)build both caches on the container builder. Run from the repository root.
# The two stages compile on the one builder at the same time, so the cold cost is one ffmpeg
# compile, not two in a row. Returns 1 when either failed (and says which).
ffmpeg_cache_seed() {
    local builder="${OT_FFMPEG_CACHE_BUILDER:-opentranscribe-builder}" platform pid kind rc=0
    local -A pids=()
    platform="$(docker version --format '{{.Server.Os}}/{{.Server.Arch}}' 2>/dev/null)" || platform="linux/amd64"
    if ! docker buildx inspect "${builder}" >/dev/null 2>&1; then
        docker buildx create --name "${builder}" >/dev/null || return 1
    fi
    for kind in backend engine; do
        _ffmpeg_cache_seed_one "${kind}" "${builder}" "${platform}" &
        pids[${kind}]=$!
    done
    for kind in backend engine; do
        pid="${pids[${kind}]}"
        if ! wait "${pid}"; then
            echo "ffmpeg cache: seeding the ${kind} stage failed" >&2
            rc=1
        fi
    done
    return "${rc}"
}
