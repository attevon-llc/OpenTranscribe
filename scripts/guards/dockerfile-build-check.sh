#!/bin/bash
# Build-check every published Dockerfile with BuildKit's own rules, without building anything.
#
# hadolint lints instructions and does not resolve build arguments or stages; this runs
# `docker buildx bake --call=check` over scripts/build/docker-bake.hcl, which evaluates each
# Dockerfile the way BuildKit does (undefined variables, stage-name casing, secrets in ARG or ENV,
# invalid platform flags) in seconds. Targets are pinned to the host architecture because the docker
# driver refuses multi-platform bakes.
# Docs: https://docs.docker.com/build/checks/ and https://docs.docker.com/reference/cli/docker/buildx/bake/
# Exit: 0 clean, 1 a Dockerfile has a finding, 3 Docker is missing or its daemon is unreachable (not measured).
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

command -v docker >/dev/null 2>&1 || {
    echo "dockerfile-build-check: docker is required (not measured)" >&2
    exit 3
}
docker info >/dev/null 2>&1 || {
    echo "dockerfile-build-check: the Docker daemon is not reachable (not measured)" >&2
    exit 3
}

case "$(uname -m)" in
    aarch64 | arm64) PLATFORM="linux/arm64" ;;
    *) PLATFORM="linux/amd64" ;;
esac

cd "$REPO_ROOT"
OUT="$(docker buildx bake -f scripts/build/docker-bake.hcl --call=check --set "*.platform=$PLATFORM" 2>&1)" || {
    printf '%s\n' "$OUT"
    exit 1
}
if grep -q '^WARNING:' <<<"$OUT"; then
    printf '%s\n' "$OUT"
    exit 1
fi
