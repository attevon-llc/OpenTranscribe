#!/bin/bash
# Runs `cargo xtask kernels ...` in the pinned kernel builder image with no network.
#
# Usage: scripts/engine/kernel-builder.sh fetch
#        scripts/engine/kernel-builder.sh <kernels args>     e.g. build --project whisper wenc wgelu
#                                                          check --project whisper --rebuild
#        scripts/engine/kernel-builder.sh -h | --help
#
# `fetch` is the one step with network: it runs `cargo fetch --locked` for engine/Cargo.lock
# (host target only) and for each kernel crate's own Cargo.lock (with the pinned kernel toolchain), in the
# image, into a registry and git cache under .claude/tmp/. Every other call mounts that cache over
# the image's and runs `cargo --offline --locked xtask kernels <args>` with `--network none`
# and CARGO_NET_OFFLINE=true, so the nested kernel builds cudakit-build starts stay offline too.
# Run `fetch` again after a Cargo.lock changes; an offline run names the crate it lacks.
# The image's CARGO_HOME (/opt/rust/cargo) stays in place for its bin/ and cuda-oxide/ (the
# codegen backend cargo-oxide built there); only registry/ and git/ come from the cache.
# Docs: https://doc.rust-lang.org/cargo/commands/cargo-fetch.html and
# https://doc.rust-lang.org/cargo/reference/config.html (net.offline).
#
# Environment:
#   KERNEL_BUILDER_IMAGE   default ot-kernel-builder:32b93c1 (engine/docker/Dockerfile.kernel-builder)
#   KERNEL_BUILDER_CARGO   the fetched cache, default <checkout>/.claude/tmp/kernel-builder-cargo
#   KERNEL_BUILDER_TARGET  CARGO_TARGET_DIR inside the container, default
#                          /src/.claude/tmp/cargo-target/kernel-builder (/src is the checkout)
set -euo pipefail

usage() { sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed '$d' | sed 's/^# \{0,1\}//'; }

case "${1:-}" in
    -h | --help)
        usage; exit 0
        ;;
    "")
        usage >&2; exit 2
        ;;
esac

repo="$(git -C "$(dirname "${BASH_SOURCE[0]}")" rev-parse --show-toplevel)"
image="${KERNEL_BUILDER_IMAGE:-ot-kernel-builder:32b93c1}"
cache="${KERNEL_BUILDER_CARGO:-$repo/.claude/tmp/kernel-builder-cargo}"
target="${KERNEL_BUILDER_TARGET:-/src/.claude/tmp/cargo-target/kernel-builder}"

# A bind mount of a missing path would create it root-owned.
mkdir -p "$cache/registry" "$cache/git"
docker_run=(docker run --rm --user "$(id -u):$(id -g)" -v "$repo:/src" -w /src/engine
    -v "$cache/registry:/opt/rust/cargo/registry" -v "$cache/git:/opt/rust/cargo/git")

if [[ "$1" == fetch ]]; then
    (($# == 1)) || {
        usage >&2; exit 2
    }
    # shellcheck disable=SC2016 # expanded inside the container
    exec "${docker_run[@]}" "$image" bash -euo pipefail -c '
        host="$(rustc -vV | sed -n "s/^host: //p")"
        toolchain="$(sed -n "s/^cuda_oxide_toolchain=//p" /opt/kernel-builder/PINS)"
        cargo fetch --locked --target "$host"
        for manifest in kernels/*/Cargo.toml; do
            cargo "+$toolchain" fetch --locked --manifest-path "$manifest"
        done
        echo "kernel builder cache ready"'
fi

if [[ -z "$(ls -A "$cache/registry")" ]]; then
    echo "kernel-builder: $cache is empty; run scripts/engine/kernel-builder.sh fetch first" >&2
    exit 2
fi
exec "${docker_run[@]}" --network none -e CARGO_NET_OFFLINE=true -e CARGO_TARGET_DIR="$target" \
    "$image" cargo --offline --locked xtask kernels "$@"
