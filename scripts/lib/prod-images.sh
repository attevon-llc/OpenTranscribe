#!/usr/bin/env bash
# Sourced by opentr.sh: build_prod_images (backend + frontend + docs, concurrently).
# Needs APP_VERSION and GIT_SHA exported by the caller.

# shellcheck source=scripts/lib/build-identity.sh
source "$(dirname "${BASH_SOURCE[0]}")/build-identity.sh"

# Build production images locally (backend + frontend + engine + docs; plus backend-lite and the
# CPU engine instead of the CUDA one when $1 is --lite).
# A --lite stack runs davidamacey/opentranscribe-backend-lite, not the full backend, so without
# building it here that image is whatever was pulled earlier and reports GIT_SHA=unknown (S6v3).
build_prod_images() {
    local lite_flag="${1:-}"
    local tag="${OT_IMAGE_TAG:-latest}" # a --fresh prod deployment tags its own (fresh_prod_dispatch)
    echo "🥽 Building production Docker images locally (tag: ${tag})..."

    # Build identity (issue #1273). The backend build context is ./backend, so the repo-root
    # VERSION file is not in the image: without these args a locally built prod backend reports
    # "unknown", which silences the About modal's stale-tab warning and its exact source link.
    # APP_VERSION and GIT_SHA are exported at the top of this script; the frontend takes the
    # same GIT_SHA so both sides of one build name the same commit.
    # The commit time, not the wall clock, so a rebuild of one commit keeps its image IDs
    # (scripts/lib/build-identity.sh).
    local build_time
    build_time="$(build_time_from_commit)"

    # The backend, frontend and docs builds share nothing, so one `bake` call builds them
    # concurrently (owner 2026-11-12, WASTE_AUDIT W14). scripts/build/docker-bake.hcl owns each
    # image's context, Dockerfile, target and fixed build args; this call adds only the tag and the
    # build identity. `--load` needs one platform, so each target is pinned to the daemon's own.
    # Docs: https://docs.docker.com/build/bake/overrides/ (--set), https://docs.docker.com/reference/cli/docker/buildx/bake/
    local logdir pids=() host_platform bake_targets=(backend frontend docs)
    logdir="$(mktemp -d -t ot-prodbuild.XXXXXX)"
    host_platform="$(docker version --format '{{.Server.Os}}/{{.Server.Arch}}' 2>/dev/null || echo linux/amd64)"
    [ -n "$lite_flag" ] && bake_targets+=(lite)
    echo "🧱 Building backend, frontend, engine and docs images concurrently (tag: ${tag})..."

    local bake_set=() target
    for target in "${bake_targets[@]}"; do
        bake_set+=(--set "${target}.platform=${host_platform}")
    done
    local repo_prefix="davidamacey/opentranscribe"
    bake_set+=(
        --set "backend.tags=${repo_prefix}-backend:${tag}"
        --set "backend.args.APP_VERSION=${APP_VERSION}" --set "backend.args.GIT_SHA=${GIT_SHA}"
        --set "backend.args.BUILD_TIME=${build_time}"
        --set "lite.tags=${repo_prefix}-backend-lite:${tag}"
        --set "lite.args.APP_VERSION=${APP_VERSION}" --set "lite.args.GIT_SHA=${GIT_SHA}"
        --set "lite.args.BUILD_TIME=${build_time}"
        --set "frontend.tags=${repo_prefix}-frontend:${tag}"
        --set "frontend.args.GIT_SHA=${GIT_SHA}"
        --set "docs.tags=${repo_prefix}-docs:${tag}"
        --set "docs.args.OT_VERSION=${APP_VERSION}" --set "docs.args.GIT_SHA=${GIT_SHA}"
    )
    docker buildx bake -f scripts/build/docker-bake.hcl --load "${bake_set[@]}" "${bake_targets[@]}" \
        >"$logdir/bake.log" 2>&1 &
    pids+=("$!")

    # The engine is in every stack (v0.8.0), so a local prod build builds it too. The script owns
    # the patched-crate contexts and the ENGINE_FEATURES / ENGINE_BUILD_JOBS build args.
    # A --lite stack runs the CPU engine image (deploy/compose/docker-compose.lite.yml) instead.
    local engine_component=engine
    [ -n "$lite_flag" ] && engine_component=engine-lite
    scripts/engine/engine-image-build.sh --component "$engine_component" \
        --tag "davidamacey/opentranscribe-${engine_component}:${tag}" \
        >"$logdir/engine.log" 2>&1 &
    pids+=("$!")

    local failed=0
    if wait "${pids[0]}"; then
        echo "✅ ${bake_targets[*]} images built"
    else
        echo "❌ ${bake_targets[*]} image build failed"
        failed=1
    fi
    echo "── ${bake_targets[*]} build log ──"
    cat "$logdir/bake.log"
    if wait "${pids[1]}"; then
        echo "✅ engine image built"
    else
        echo "❌ engine image build failed"
        failed=1
    fi
    echo "── engine build log ──"
    cat "$logdir/engine.log"
    rm -rf "$logdir"
    [ "$failed" -eq 0 ] || exit 1

    echo "✅ Local production images built successfully"
}
