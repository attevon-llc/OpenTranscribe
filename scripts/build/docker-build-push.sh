#!/bin/bash
set -e

# Docker Build and Push Script for OpenTranscribe
# Quick fix for pushing Docker images to Docker Hub locally

# shellcheck source=scripts/lib/log.sh
source "$(dirname "${BASH_SOURCE[0]}")/../lib/log.sh"
# shellcheck source=scripts/lib/scan-report-dir.sh
source "$(dirname "${BASH_SOURCE[0]}")/../lib/scan-report-dir.sh"
# shellcheck source=scripts/lib/builder-select.sh
source "$(dirname "${BASH_SOURCE[0]}")/../lib/builder-select.sh"
# shellcheck source=scripts/lib/image-signing.sh
source "$(dirname "${BASH_SOURCE[0]}")/../lib/image-signing.sh"
# shellcheck source=scripts/lib/docker-build-push-usage.sh
source "$(dirname "${BASH_SOURCE[0]}")/../lib/docker-build-push-usage.sh"
# shellcheck source=scripts/lib/build-identity.sh
source "$(dirname "${BASH_SOURCE[0]}")/../lib/build-identity.sh"
# shellcheck source=scripts/lib/docker-build-push/prereqs.sh
source "$(dirname "${BASH_SOURCE[0]}")/../lib/docker-build-push/prereqs.sh"
# shellcheck source=scripts/lib/docker-build-push/security-scan.sh
source "$(dirname "${BASH_SOURCE[0]}")/../lib/docker-build-push/security-scan.sh"
# shellcheck source=scripts/lib/docker-build-push/platforms.sh
source "$(dirname "${BASH_SOURCE[0]}")/../lib/docker-build-push/platforms.sh"
# shellcheck source=scripts/lib/docker-build-push/build-args.sh
source "$(dirname "${BASH_SOURCE[0]}")/../lib/docker-build-push/build-args.sh"
# shellcheck source=scripts/lib/docker-build-push/publish.sh
source "$(dirname "${BASH_SOURCE[0]}")/../lib/docker-build-push/publish.sh"

# Configuration
DOCKERHUB_USERNAME="${DOCKERHUB_USERNAME:-davidamacey}"
REPO_BACKEND="${DOCKERHUB_USERNAME}/opentranscribe-backend"
REPO_BACKEND_LITE="${DOCKERHUB_USERNAME}/opentranscribe-backend-lite"
REPO_FRONTEND="${DOCKERHUB_USERNAME}/opentranscribe-frontend"
REPO_DOCS="${DOCKERHUB_USERNAME}/opentranscribe-docs"
REPO_ENGINE="${DOCKERHUB_USERNAME}/opentranscribe-engine"

# Get commit SHA for tagging
COMMIT_SHA=$(git rev-parse --short HEAD)
BRANCH=$(git rev-parse --abbrev-ref HEAD)

# Usage text needs no Docker, and loading the component table runs `docker buildx bake --print`.
case "${1:-}" in
    help | --help | -h)
        show_usage
        exit 0
        ;;
esac

# shellcheck source=scripts/lib/component-platforms.sh
source "$(dirname "${BASH_SOURCE[0]}")/../lib/component-platforms.sh"
# shellcheck source=scripts/lib/component-builds.sh
source "$(dirname "${BASH_SOURCE[0]}")/../lib/component-builds.sh"

# PLATFORMS is an explicit OVERRIDE, not the default any more (issue #680 —
# the old unconditional "linux/amd64,linux/arm64" default is exactly what let a
# broken/degraded arm64 backend leg publish under the same tag as a good amd64
# one with nothing to notice). Leave unset to use COMPONENT_PLATFORMS above;
# set it to force every component being built onto the same platform list
# (e.g. `PLATFORMS=linux/amd64 $0 backend` for a quick single-arch build).
PLATFORMS="${PLATFORMS:-}"
BUILD_TARGET="${1:-all}"

# Remote builder configuration
# Set USE_REMOTE_BUILDER=true to use remote ARM64 builder (much faster!)
# Set REMOTE_BUILDER_NAME to override the builder name
USE_REMOTE_BUILDER="${USE_REMOTE_BUILDER:-false}"
REMOTE_BUILDER_NAME="${REMOTE_BUILDER_NAME:-opentranscribe-multiarch}"
export DEFAULT_BUILDER_NAME="opentranscribe-builder"

# BUILD_MODE=local  — build for the host arch only, --load into the local daemon,
#                     push NOTHING. This is what the release flow uses to produce
#                     images it can scan and run the release scenarios against
#                     BEFORE anything reaches Docker Hub.
# BUILD_MODE=push   — the historical behaviour: multi-arch, --push (default, so
#                     existing callers are unaffected).
#
# Until this existed, EVERY path through this script ended in `buildx --push`:
# there was no way to build a release candidate without publishing it, which
# meant :latest — what every existing user pulls — moved before any release test
# had run against it.
#
# --load cannot export a multi-arch manifest, so local mode is single-ARCH by
# necessity — but not single-arch-HOST. Set PLATFORMS to one platform to choose which
# leg local mode builds, or point DOCKER_CONTEXT at a native builder of that arch.
# See build_platforms() for why: "the other arch is validated after publish" was the
# standing answer here and it is what let a broken arm64 backend reach Docker Hub (#680).
BUILD_MODE="${BUILD_MODE:-push}"

# Publish the moving :latest tag alongside :vX.Y.Z. The release flow sets this to
# false and moves :latest afterwards with `buildx imagetools create`, which copies
# the manifest by digest — so :latest and :vX.Y.Z are provably the same bytes
# rather than two independent builds that happen to share a source tree.
PUSH_LATEST="${PUSH_LATEST:-true}"

# Share a BuildKit layer cache through the registry (`<repo>:buildcache-<scope>`).
# OPT-IN and default OFF — see build_cache_args() for the full reasoning, including why
# `--cache-to` is push-mode only and why nothing here forces the remote builder.
BUILD_CACHE_REGISTRY="${BUILD_CACHE_REGISTRY:-false}"

# Print each leg's resolved Bake definition (`bake --print`) and build nothing.
DRY_RUN="${DRY_RUN:-false}"

# Build identity baked into the images. The backend build context is ./backend,
# so the repo-root VERSION file is NOT in the image — these args are the only
# source a prod container has for its own version. See backend/app/core/version.py.
GIT_SHA_FULL="$(git rev-parse HEAD 2>/dev/null || echo unknown)"
BUILD_TIME="$(build_time_from_commit)"

# ---------------------------------------------------------------------------
# Build-mode helpers. One place decides platform / output / tag set, so the four
# build functions cannot drift apart on it.
# ---------------------------------------------------------------------------

# Function to show usage
# Main script
main() {
    # list-platforms needs no Docker, no version, and no login — it just prints
    # the table, mirroring `security-scan.sh list-components`.
    if [ "${BUILD_TARGET}" = "list-platforms" ]; then
        list_platforms
        exit 0
    fi

    # Usage text needs no Docker either: without this, `help` first ran the docker/login/builder
    # checks below (and failed on a host with no Docker) before printing it.
    if [ "${BUILD_TARGET}" = "help" ] || [ "${BUILD_TARGET}" = "--help" ] || [ "${BUILD_TARGET}" = "-h" ]; then
        show_usage
        exit 0
    fi

    if ! assert_platform_table_matches_scan_components; then
        print_error "Refusing to continue: the platform table and the scan-component list disagree"
        exit 1
    fi

    # Version management - read from VERSION file or environment variable
    if [ -n "${VERSION}" ]; then
        # Use VERSION from environment variable
        SEMVER="${VERSION}"
    elif [ -f "VERSION" ]; then
        # Read VERSION from file
        SEMVER=$(tr -d '[:space:]' <VERSION)
    else
        # Default version if neither exists
        SEMVER="v0.0.0"
    fi

    # --- BEGIN version-validate ---
    # Validate semantic version format (vX.Y.Z or X.Y.Z), OR a throwaway dev tag
    # (dev-<git-sha>) for testing an unreleased commit against a downstream consumer
    # without touching the release ledger. A dev tag is never normalized with a 'v' prefix,
    # so it can never collide with a real version tag, and it NEVER moves :latest — the
    # default PUSH_LATEST=true would otherwise point every fresh install at an unreleased
    # build.
    if [[ "${SEMVER}" =~ ^dev-[0-9a-f]{7,40}$ ]]; then
        if [ "${PUSH_LATEST}" = "true" ]; then
            print_warning "dev tag ${SEMVER}: forcing PUSH_LATEST=false (:latest is release-only)"
        fi
        PUSH_LATEST=false
    elif [[ ! "${SEMVER}" =~ ^v?[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
        print_error "Invalid semantic version format: ${SEMVER}"
        print_error "Expected format: v1.2.3, 1.2.3, or dev-<git-sha>"
        exit 1
    elif [[ ! "${SEMVER}" =~ ^v ]]; then
        SEMVER="v${SEMVER}"
    fi
    # --- END version-validate ---

    # Parse version for tagging (only full version used now)
    VERSION_FULL="${SEMVER}" # e.g., v1.2.3

    print_info "OpenTranscribe Docker Build & Push Script"
    print_info "=========================================="
    print_info "Version: ${VERSION_FULL}"
    print_info "Commit:  ${COMMIT_SHA}"
    print_info "Branch:  ${BRANCH}"
    print_info ""

    # Warn if using default version
    if [ "${SEMVER}" = "v0.0.0" ]; then
        print_warning "No VERSION file or VERSION env var found, using default: ${SEMVER}"
        print_warning "Create a VERSION file or set VERSION environment variable for production builds"
        print_info ""
    fi

    # Keyed cosign signing of what push mode publishes (scripts/lib/image-signing.sh). The key is
    # checked BEFORE the build: a push that cannot be signed must not start. DRY_RUN needs no key;
    # local mode pushes nothing; dev-<sha> throwaway tags are never signed. The release flow does
    # not come through here (it builds in local mode and signs in 80-publish.sh).
    SIGN_PUSHED_IMAGES=false
    if [ "${BUILD_MODE}" = "push" ] && [[ "${BUILD_TARGET}" =~ ^(backend|lite|frontend|docs|engine|engine-[a-z0-9]+|all|auto)$ ]] &&
        [[ ! "${SEMVER}" =~ ^dev- ]]; then
        SIGN_PUSHED_IMAGES=true
        # shellcheck disable=SC2034  # read by imgsign_dry_run in lib/image-signing.sh
        IMGSIGN_DRY_RUN="${DRY_RUN}"
        if ! imgsign_preflight; then
            print_error "Cannot sign the images, refusing to push: ${IMGSIGN_PROBLEMS[*]}"
            print_info "Install the pinned cosign: scripts/ops/install-cosign.sh; export COSIGN_KEY=<path> COSIGN_PASSWORD=..."
            exit 1
        fi
    fi

    CACHE_FLAG=""
    # shellcheck disable=SC2034  # NO_CACHE=true forces a rebuild; CACHE_FLAG is read by lib/component-builds.sh
    if [ "${NO_CACHE}" = "true" ]; then
        CACHE_FLAG="--no-cache"
        print_info "Building without cache (NO_CACHE=true)"
    fi

    # Check prerequisites
    assert_local_mode_is_single_platform
    check_docker
    check_docker_login

    # Select the builder for THIS process (scripts/lib/builder-select.sh)
    select_buildx_builder

    # Track which components were built for parallel scanning
    BUILT_COMPONENTS=()

    case "${BUILD_TARGET}" in
        backend)
            print_info "Building backend only..."
            build_backend
            BUILT_COMPONENTS+=("backend")
            ;;
        lite)
            print_info "Building lite backend only..."
            build_backend_lite
            BUILT_COMPONENTS+=("lite")
            ;;
        frontend)
            print_info "Building frontend only..."
            build_frontend
            BUILT_COMPONENTS+=("frontend")
            ;;
        docs)
            print_info "Building docs only..."
            build_docs
            BUILT_COMPONENTS+=("docs")
            ;;
        engine | engine-*)
            is_engine_component "${BUILD_TARGET}" || {
                print_error "Invalid option: ${BUILD_TARGET}"
                show_usage
                exit 1
            }
            print_info "Building ${BUILD_TARGET} only..."
            build_engine "${BUILD_TARGET}"
            BUILT_COMPONENTS+=("${BUILD_TARGET}")
            ;;
        all)
            print_info "Building backend, lite, frontend, docs, and every engine image..."
            build_backend
            build_backend_lite
            build_frontend
            build_docs
            local engine_component
            for engine_component in "${ENGINE_COMPONENTS[@]}"; do
                build_engine "${engine_component}"
            done
            BUILT_COMPONENTS+=("backend" "lite" "frontend" "docs" "${ENGINE_COMPONENTS[@]}")
            ;;
        auto)
            print_info "Auto-detecting changes..."

            if detect_changes "backend"; then
                build_backend
                build_backend_lite
                BUILT_COMPONENTS+=("backend" "lite")
            fi

            if detect_changes "frontend"; then
                build_frontend
                BUILT_COMPONENTS+=("frontend")
            fi

            if detect_changes "docs-site"; then
                build_docs
                BUILT_COMPONENTS+=("docs")
            fi

            if detect_changes "engine"; then
                local engine_component
                for engine_component in "${ENGINE_COMPONENTS[@]}"; do
                    build_engine "${engine_component}"
                done
                BUILT_COMPONENTS+=("${ENGINE_COMPONENTS[@]}")
            fi

            if [ ${#BUILT_COMPONENTS[@]} -eq 0 ]; then
                print_warning "No changes detected in backend, frontend, docs-site, or engine"
                print_info "Use '$0 all' to force build all images"
                exit 0
            fi
            ;;
        scan)
            print_info "Security scan only mode..."
            scan_only

            # Opt-in, same reasoning as the main path: this git-commits and
            # pushes security/reports/ onto the current branch.
            if [ "${PUSH_SECURITY_REPORTS:-false}" = "true" ]; then
                print_info ""
                print_info "📋 Pushing security reports..."
                SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
                if [ -f "${SCRIPT_DIR}/../security/push-security-reports.sh" ]; then
                    VERSION="${VERSION_FULL}" "${SCRIPT_DIR}/../security/push-security-reports.sh" || {
                        print_warning "⚠️  Security reports push had issues (see above for details)"
                    }
                fi
            else
                print_info ""
                print_info "📋 Security reports left uncommitted (PUSH_SECURITY_REPORTS=true to commit+push)"
            fi
            exit 0
            ;;
        cleanup)
            print_info "Cleanup mode - removing old partial version tags..."
            cleanup_old_tags
            exit 0
            ;;
        *)
            print_error "Invalid option: ${BUILD_TARGET}"
            show_usage
            exit 1
            ;;
    esac

    if [ "${SIGN_PUSHED_IMAGES}" = "true" ]; then
        sign_pushed_images "${BUILT_COMPONENTS[@]}"
    fi

    # Run parallel security scans on all built components
    if [ ${#BUILT_COMPONENTS[@]} -gt 0 ]; then
        run_parallel_scans "${BUILT_COMPONENTS[@]}"
    fi

    print_success "All builds completed successfully!"
    print_info ""

    # Report what actually happened. This summary used to say "Images pushed to
    # Docker Hub" and list :latest unconditionally, which in local mode (or with
    # PUSH_LATEST=false) described a push that never occurred.
    local _dest
    if [ "${BUILD_MODE}" = "local" ]; then
        _dest="loaded into the LOCAL Docker daemon (nothing pushed)"
    else
        _dest="pushed to Docker Hub"
    fi
    print_info "Images ${_dest} with version ${VERSION_FULL}:"

    # Listed from BUILT_COMPONENTS, so `auto` names only what it built and docs is not left out.
    local component repo
    for component in "${BUILT_COMPONENTS[@]}"; do
        repo="$(component_repo "${component}")"
        print_info "${component}:"
        print_info "  - ${repo}:${VERSION_FULL}"
        if [ "${PUSH_LATEST}" = "true" ]; then print_info "  - ${repo}:latest"; fi
    done

    if [ "${BUILD_MODE}" != "local" ]; then
        print_info ""
        print_info "To pull:"
        print_info "  docker pull ${REPO_BACKEND}:${VERSION_FULL}   # Specific version"
        [ "${PUSH_LATEST}" = "true" ] &&
            print_info "  docker pull ${REPO_BACKEND}:latest      # Always latest"
    fi
    if [ "${PUSH_LATEST}" != "true" ] && [ "${BUILD_MODE}" != "local" ]; then
        print_info ""
        print_info "NOTE: :latest was NOT moved. Promote it by digest once validated:"
        print_info "  docker buildx imagetools create -t ${REPO_BACKEND}:latest ${REPO_BACKEND}:${VERSION_FULL}"
    fi

    # Show build performance info if using emulation. Local mode builds host-arch
    # only, so QEMU is never involved there regardless of the effective platform set.
    if [ "${BUILD_MODE}" != "local" ] && [ "${USE_REMOTE_BUILDER}" = "false" ] && [[ "$(effective_platforms_for_target "${BUILD_TARGET}")" == *"arm64"* ]]; then
        print_info ""
        print_info "⚡ Performance Tip:"
        print_info "You used QEMU emulation for ARM64 builds (10-20x slower than native)"
        print_info "To speed up future builds, set up a remote ARM64 builder:"
        print_info "  1. Run: ./scripts/build/setup-remote-builder.sh setup"
        print_info "  2. Then: USE_REMOTE_BUILDER=true $0"
    fi

    # Commit and push security reports — OPT-IN.
    #
    # push-security-reports.sh performs a `git commit` + `git push` of
    # security/reports/ onto WHATEVER BRANCH IS CHECKED OUT. Running that
    # automatically from a build is surprising in normal use and actively unsafe
    # during a release: it races the release commit, can land scan output on a
    # release tag's branch, and mutates the working tree in the middle of a
    # multi-stage pipeline.
    #
    # The release flow invokes it explicitly at the end, on master, after tagging.
    if [ "${PUSH_SECURITY_REPORTS:-false}" != "true" ]; then
        print_info ""
        print_info "📋 Security reports left uncommitted (PUSH_SECURITY_REPORTS=true to commit+push)"
        return 0
    fi

    print_info ""
    print_info "📋 Pushing security reports..."

    SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    if [ -f "${SCRIPT_DIR}/../security/push-security-reports.sh" ]; then
        VERSION="${VERSION_FULL}" "${SCRIPT_DIR}/../security/push-security-reports.sh" || {
            print_warning "⚠️  Security reports push had issues (see above for details)"
            print_info "You can manually run: ./scripts/security/push-security-reports.sh"
        }
    else
        print_warning "push-security-reports.sh not found, skipping auto-push"
    fi
}

# Run main function — but only when EXECUTED, not when sourced.
#
# Sourcing is how scripts/test/selftests/test-scan-not-a-pass.sh exercises
# run_security_scan / evaluate_scan_statuses / run_parallel_scans directly. The
# alternative — driving those branches through a real build — needs Docker Hub
# credentials and multi-gigabyte images, i.e. they would not be tested at all.
if [ "${BASH_SOURCE[0]}" = "${0}" ]; then
    main
fi
