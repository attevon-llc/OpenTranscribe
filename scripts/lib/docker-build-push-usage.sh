#!/bin/bash
# Usage text of scripts/docker-build-push.sh, split out so the build script stays under its
# size cap. Sourced by it; needs no Docker. Uses the caller's $0 and its own environment names.

[[ -n "${_OT_DBP_USAGE_LOADED:-}" ]] && return 0
_OT_DBP_USAGE_LOADED=1

show_usage() {
    cat << EOF
Usage: $0 [OPTION]

Build and push Docker images to Docker Hub

Options:
    backend        Build and push only the full/CUDA backend image (amd64-only for now)
    lite           Build and push only the lite/CPU backend image (amd64 + arm64)
    frontend       Build and push only frontend image
    docs           Build and push only docs image (nginx:alpine + Docusaurus static)
    blackwell      Build and push Blackwell backend image (arm64, GPU-generation-gated,
                   never included by all/auto — see build_backend_blackwell)
    all            Build and push backend, lite, frontend, and docs (default)
    auto           Auto-detect changes and build only changed components
    scan           Security scan only (pull latest images, scan, push reports)
    cleanup        Delete old partial version tags (vX, vX.X) from Docker Hub
    list-platforms Print component<TAB>capability<TAB>platforms and exit (no Docker needed)
    help           Show this help message

Tag grammar (issue #680): capability lives in the REPOSITORY (backend=CUDA,
backend-lite=CPU), restated in the tag as a leg — vX.Y.Z-<cap>-<arch> — with
vX.Y.Z itself assembled as a multi-arch INDEX from that repo's own legs only.
:latest is a digest-copy of the index, never an independent build.

Environment Variables:
    VERSION                   Semantic version (e.g., v1.2.3) - overrides VERSION file
    DOCKERHUB_USERNAME        Docker Hub username (default: davidamacey)
    PLATFORMS                 Explicit OVERRIDE of the per-component platform table
                               (see \`$0 list-platforms\`) — unset by default, so each
                               component builds only its declared platforms.
    USE_REMOTE_BUILDER        Use remote ARM64 builder for faster builds (default: false)
    REMOTE_BUILDER_NAME       Remote builder name (default: opentranscribe-multiarch)
    NO_CACHE                  Build without cache (default: false)
    BUILD_CACHE_REGISTRY      Share a BuildKit layer cache through the registry as
                               <repo>:buildcache-<arch-scope> (default: false). Opt-in:
                               the build and publish stages run on DIFFERENT builders, so
                               each has its own cache and publish repeats build's work.
                               --cache-to is push-mode only; BUILD_MODE=local publishes
                               nothing and only READS the cache.
    SKIP_SECURITY_SCAN        Skip security scanning (default: false)
    COSIGN_KEY, COSIGN_PASSWORD  Push mode signs the pushed digests with cosign and refuses to
                              start without them (DRY_RUN, BUILD_MODE=local and dev-<sha> tags need
                              none); see docs-site/docs/developer-guide/releasing.md
    FAIL_ON_SECURITY_ISSUES   Fail build if security issues found (default: false)
    FAIL_ON_CRITICAL          Fail scan if CRITICAL vulnerabilities found (default: false)

Examples:
    $0              # Build and push both images with security scanning
    $0 backend      # Build and push only backend
    $0 auto         # Auto-detect and build changed components
    $0 scan         # Security scan only (no build, pulls latest images)

    # Specify version (creates tags: latest, v1.2.3)
    VERSION=v1.2.3 $0 all

    # Version from VERSION file (recommended for releases)
    echo "v1.2.3" > VERSION
    $0 all

    # Use remote ARM64 builder for 10-20x faster builds
    USE_REMOTE_BUILDER=true $0 all

    # Build without cache (fresh build)
    NO_CACHE=true $0 frontend

    # Build only for current platform (faster)
    PLATFORMS=linux/amd64 $0 backend

    # Skip security scanning for faster builds
    SKIP_SECURITY_SCAN=true $0 all

    # Fail build if security issues found (recommended for CI)
    FAIL_ON_SECURITY_ISSUES=true FAIL_ON_CRITICAL=true $0 all

Versioning:
    The script supports semantic versioning via VERSION file or environment variable:
    - Creates tags: latest, vX.Y.Z (full version only)
    - Version can be specified as v1.2.3 or 1.2.3 (v prefix added automatically)
    - Environment variable VERSION overrides VERSION file
    - If neither exists, defaults to v0.0.0 with a warning
    - Use 'cleanup' command to remove old partial version tags (vX, vX.X)

Remote Builder Setup:
    For dramatically faster ARM64 builds, set up a remote builder:
    1. Run: ./scripts/setup-remote-builder.sh setup
    2. Follow the interactive prompts to configure your Mac Studio
    3. Use: USE_REMOTE_BUILDER=true $0

    This uses native ARM64 compilation instead of QEMU emulation (10-20x faster!)

Security Scanning:
    After building, images are automatically scanned with:
    - Hadolint: Dockerfile linting
    - Dockle: CIS best practices
    - Trivy: Vulnerability scanning
    - Grype: Additional vulnerability scanning
    - Syft: SBOM generation
    Reports: ./security-reports/ (push-mode release semver only), else ./.security-reports-local/
EOF
}
