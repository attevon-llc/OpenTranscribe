#!/bin/bash
# Rust gates for the engine spike workspace (tools/engine-spikes/): fmt, clippy, test, doc, deny,
# shear.
#
# The pre-commit hooks `engine-spikes-*` call this, one gate per hook, so a failure names its
# gate. Run it by hand the same way:
#
#     scripts/engine/engine-spikes-gate.sh fmt|clippy|test|doc|deny|shear|all
#
# The gates are the standard Rust ones: `cargo fmt --check`, `cargo clippy
# --all-targets -D warnings`, `cargo test --locked`, `cargo doc` with warnings (broken links)
# denied, `cargo deny check`, `cargo shear --locked` (a dependency no source line uses). `clippy`
# and `test` also build every GPU feature set listed in GPU_FEATURE_SETS: the driver-only CUDA
# builds need no toolkit, so they compile on any host. No GPU is touched by any gate.
#
# The target dir defaults to a kept dir under the main checkout's .claude/tmp/cargo-target/:
# `engine-spikes` for the main checkout, `engine-spikes-<12 hex of the sha256 of the worktree's
# root>` for a worktree (ot_cargo_target_dir, scripts/release-tests/lib/main-checkout.sh; cargo's
# fingerprints include absolute paths, so one dir per checkout, see engine-cargo-hook.sh).
# `release-tidy.sh --yes` removes the dirs of checkouts that no longer exist. Export
# CARGO_TARGET_DIR to put a lane's build elsewhere.
set -euo pipefail

usage() {
    sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed '$d' | sed 's/^# \{0,1\}//'
}

case "${1:-}" in
    -h | --help | help)
        usage; exit 0
        ;;
    fmt | clippy | test | doc | deny | shear | all) gate="$1" ;;
    *)
        usage >&2; exit 2
        ;;
esac

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
WORKSPACE="$REPO_ROOT/tools/engine-spikes"
# shellcheck source=scripts/release-tests/lib/main-checkout.sh
source "$REPO_ROOT/scripts/release-tests/lib/main-checkout.sh"
export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$(ot_cargo_target_dir engine-spikes "$REPO_ROOT")}"
cd "$WORKSPACE"

# "<package>:<comma separated features>" pairs, one per GPU build the gates must compile.
GPU_FEATURE_SETS=(
    "spike-diar:cuda-rtx30,stage-timings"
    "spike-diar:cuda"
    "spike-coresidency:cuda-rtx30"
    "spike-coresidency:cuda"
)
# The CTranslate2 leg compiles CTranslate2 from source (cmake, C++): minutes cold, so it is opt-in.
# Set ENGINE_SPIKES_WITH_CT2=1 to include it in clippy and test.
if [[ "${ENGINE_SPIKES_WITH_CT2:-0}" == "1" ]]; then
    GPU_FEATURE_SETS+=("spike-coresidency:cuda-rtx30,ct2")
fi

run_fmt() { cargo fmt --all -- --check; }

run_clippy() {
    cargo clippy --workspace --all-targets --locked -- -D warnings
    local set
    for set in "${GPU_FEATURE_SETS[@]}"; do
        cargo clippy -p "${set%%:*}" --features "${set#*:}" --all-targets --locked -- -D warnings
    done
}

run_test() {
    cargo test --workspace --locked
    local set
    for set in "${GPU_FEATURE_SETS[@]}"; do
        cargo test -p "${set%%:*}" --features "${set#*:}" --locked
    done
}

run_doc() { RUSTDOCFLAGS="-D warnings" cargo doc --workspace --no-deps --locked; }

run_deny() {
    command -v cargo-deny >/dev/null || {
        echo "cargo-deny is not installed: cargo install cargo-deny --locked" >&2
        exit 1
    }
    cargo deny check
}

run_shear() {
    command -v cargo-shear >/dev/null || {
        echo "cargo-shear is not installed: cargo install cargo-shear --locked" >&2
        exit 1
    }
    cargo shear --locked --deny-warnings
}

case "$gate" in
    fmt) run_fmt ;;
    clippy) run_clippy ;;
    test) run_test ;;
    doc) run_doc ;;
    deny) run_deny ;;
    shear) run_shear ;;
    all)
        run_fmt
        run_clippy
        run_test
        run_doc
        run_deny
        run_shear
        ;;
esac
