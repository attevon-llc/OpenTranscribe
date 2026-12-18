#!/bin/bash
# Rust gates for the engine workspace (engine/): fmt, clippy, test, doc, deny, shear.
#
# The one entry point for the pre-commit hooks `engine-*` and for .github/workflows/engine.yml,
# so a hook, CI and a human run the same command. Each arm is one of the Rust gates:
#
#     scripts/engine-cargo-hook.sh fmt|clippy|test|doc|deny|shear|kernels|fixtures|all
#
#   fmt     cargo fmt --all -- --check
#   clippy  cargo clippy --workspace --all-targets --locked -- -D warnings, then the same on every
#           feature leg below
#   test    cargo test --workspace --locked, then two crates with `kernels` on, with
#           OT_ENGINE_TEST_FFMPEG = the pinned FFmpeg's `test` profile (scripts/engine-test-ffmpeg.sh
#           builds it through the engine Dockerfile on first use; needs Docker)
#   doc     cargo doc --workspace --no-deps --locked, rustdoc warnings denied, then the same on
#           every feature leg below
#   deny    cargo deny check (licences, bans, sources, advisories)
#   shear   cargo shear --locked --deny-warnings (dependencies no source line uses, or that belong
#           in [dev-dependencies]; deliberate exceptions are `[package.metadata.cargo-shear]
#           ignored` entries, each with a comment saying why), once in every Rust workspace
#           under engine/ (SHEAR_WORKSPACES: engine/ itself, the three kernels crates and fuzz/,
#           each of which declares its own [workspace]); every workspace runs, then any failure
#           fails the gate
#   kernels cargo xtask kernels check (committed PTX/cubins, manifests, embeds, feature gate)
#   fixtures cargo xtask fixtures check (the bytes of committed binaries under engine/ against
#           engine/xtask/fixtures-budget.txt, a number that only goes down)
#
# Features are off by default, so the default leg never compiles the code they gate: the embedded
# CUDA kernels (`kernels`), the native Whisper backend's CUDA lane, the speakrs backends
# (`cpu`, `cuda-rtx30`, `cuda`). Every image ships one of those sets, so clippy and doc also run
# once per FEATURE_LEGS entry, over the whole workspace: crates the leg's features do not touch
# keep their default-leg artifacts (same target dir, same flags) and nothing builds twice, and a
# crate gaining a feature-gated target is covered without editing this list. The GPU-only tests
# (`topk_gpu`, `real_device`, `native_registry_gpu`) stay env-gated or `#[ignore]`d and pass or
# skip without a card.
#
# The legs are the sets the images build (engine/docker/Dockerfile ENGINE_FEATURES, expanded
# through ot-engine-server/Cargo.toml's `cuda-rtx30`, `cuda` and `cpu`) with `kernels` added where
# an image carries CUDA, minus `parakeet`: scriptrs needs the U1 patch (`cargo xtask upstream
# vendor`), which a gate run does not apply. Update a leg when those feature lists change.
#
#   cuda-rtx30,cpu   the default image
#   cuda             the portable CUDA image
#   cpu              the CPU-only image: speakrs on the CPU, native Whisper on the CPU backend
#                    (`whisper-cpu`), no CUDA kernels
#
# Only the `kernels` code is also run by `test` (two crates, on a host with no card); the image
# legs are compiled and linted, since running speakrs needs models.
#
# Runs from engine/. CARGO_TARGET_DIR defaults to <repo>/.claude/tmp/cargo-target/hooks (never
# into the tree); a lane exports its own. Incremental builds are off (engine/.cargo/config.toml) so the
# target dir stays small. No gate needs a GPU, CUDA or a container.
set -euo pipefail

usage() {
    sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed '$d' | sed 's/^# \{0,1\}//'
}

case "${1:-}" in
    -h | --help | help)
        usage; exit 0
        ;;
    fmt | clippy | test | doc | deny | shear | kernels | fixtures | all) gate="$1" ;;
    *)
        usage >&2; exit 2
        ;;
esac

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$REPO_ROOT/.claude/tmp/cargo-target/hooks}"
cd "$REPO_ROOT/engine"

# The feature legs (header): cargo arguments after the subcommand, one string per leg.
FEATURE_LEGS=(
    "--workspace --features ot-engine-server/kernels,ot-engine-server/cpu,ot-engine-diar/cuda-rtx30"
    "--workspace --features ot-engine-server/kernels,ot-engine-diar/cuda"
    "-p ot-engine-server --features cpu"
)

# Packages that own `kernels` code, and the one flag that turns it on for both: the test leg.
KERNEL_PKGS=(-p ot-engine-gpu -p ot-engine-server)
KERNEL_FEATURES=(--features ot-engine-server/kernels)

# Runs `cargo <args...>` once per feature leg; the leg's arguments go before `--`-style tails.
each_leg() {
    local leg
    local -a args
    for leg in "${FEATURE_LEGS[@]}"; do
        read -ra args <<<"$leg"
        echo "== feature leg: $leg" >&2
        "$@" "${args[@]}"
    done
}

run_fmt() { cargo fmt --all -- --check; }

clippy_leg() { cargo clippy "$@" --all-targets --locked -- -D warnings; }

run_clippy() {
    cargo clippy --workspace --all-targets --locked -- -D warnings
    each_leg clippy_leg
}

# The media tests make their fixtures with the pinned FFmpeg's `test` profile (lavfi device and
# fixture components; backend/docker/ffmpeg.sh), built once through the image's Dockerfile and
# found by key: an unset OT_ENGINE_TEST_FFMPEG is resolved here, a set one is the caller's choice.
run_test() {
    if [[ -z "${OT_ENGINE_TEST_FFMPEG:-}" ]]; then
        OT_ENGINE_TEST_FFMPEG="$("$REPO_ROOT/scripts/engine-test-ffmpeg.sh")"
        export OT_ENGINE_TEST_FFMPEG
    fi
    cargo test --workspace --locked
    cargo test "${KERNEL_PKGS[@]}" "${KERNEL_FEATURES[@]}" --locked
}

doc_leg() { RUSTDOCFLAGS="-D warnings" cargo doc "$@" --no-deps --locked; }

run_doc() {
    RUSTDOCFLAGS="-D warnings" cargo doc --workspace --no-deps --locked
    each_leg doc_leg
}

run_deny() {
    command -v cargo-deny >/dev/null || {
        echo "cargo-deny is not installed: cargo install cargo-deny --locked" >&2
        exit 1
    }
    cargo deny check
}

# Every manifest under engine/ that opens its own [workspace], relative to engine/: cargo-shear
# reads one workspace per run, so a run from engine/ never sees the others.
SHEAR_WORKSPACES=(
    .
    kernels/ot-engine-kernels
    kernels/ot-nn-kernels
    kernels/ot-whisper-kernels
    fuzz
)

run_shear() {
    command -v cargo-shear >/dev/null || {
        echo "cargo-shear is not installed: cargo install cargo-shear --locked" >&2
        exit 1
    }
    local dir failed=()
    for dir in "${SHEAR_WORKSPACES[@]}"; do
        echo "== cargo shear: engine/$dir" >&2
        (cd "$dir" && cargo shear --locked --deny-warnings) || failed+=("$dir")
    done
    if ((${#failed[@]})); then
        echo "cargo shear failed in: ${failed[*]}" >&2
        return 1
    fi
}

run_kernels() { cargo --locked xtask kernels check; }

run_fixtures() { cargo --locked xtask fixtures check; }

case "$gate" in
    fmt) run_fmt ;;
    clippy) run_clippy ;;
    test) run_test ;;
    doc) run_doc ;;
    deny) run_deny ;;
    shear) run_shear ;;
    kernels) run_kernels ;;
    fixtures) run_fixtures ;;
    all)
        run_fmt
        run_clippy
        run_test
        run_doc
        run_deny
        run_shear
        run_kernels
        run_fixtures
        ;;
esac
