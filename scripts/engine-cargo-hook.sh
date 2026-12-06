#!/bin/bash
# Rust gates for the engine workspace (engine/): fmt, clippy, test, doc, deny, shear.
#
# The one entry point for the pre-commit hooks `engine-*` and for .github/workflows/engine.yml,
# so a hook, CI and a human run the same command. Each arm is one gate of ~/.claude/rules/rust.md:
#
#     scripts/engine-cargo-hook.sh fmt|clippy|test|doc|deny|shear|ratchet|kernels|all
#
#   fmt     cargo fmt --all -- --check
#   clippy  cargo clippy --workspace --all-targets --locked -- -D warnings, then the same for the
#           two crates the `kernels` feature touches, with that feature on
#   test    cargo test --workspace --locked, then those two crates with `kernels` on
#   doc     cargo doc --workspace --no-deps --locked, rustdoc warnings denied, then the same two
#           crates with `kernels` on
#   deny    cargo deny check (licences, bans, sources, advisories)
#   shear   cargo shear --locked --deny-warnings (dependencies no source line uses, or that belong
#           in [dev-dependencies]; deliberate exceptions are `[package.metadata.cargo-shear]
#           ignored` entries, each with a comment saying why)
#   ratchet scripts/guards/check_rust_lint_ratchet.py: rustc lints with findings left may not grow
#   kernels cargo xtask kernels check (committed PTX/cubins, manifests, embeds, feature gate)
#
# The `kernels` feature is off by default (`cargo xtask kernels check` fails if a default build
# turns it on while an area is source-only), so the default runs never compile TopK, the embedded
# artifacts or `ot-engine client topk-bench`. The second leg of clippy, test and doc does, for
# just `ot-engine-gpu` and `ot-engine-server`: the only crates with feature-gated code, so every
# other crate is reused from the default leg (same target dir, same flags) and nothing builds
# twice. The GPU-only tests (`topk_gpu`, `real_device`) stay env-gated or `#[ignore]`d and pass
# or skip without a card.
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
    fmt | clippy | test | doc | deny | shear | ratchet | kernels | all) gate="$1" ;;
    *)
        usage >&2; exit 2
        ;;
esac

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$REPO_ROOT/.claude/tmp/cargo-target/hooks}"
cd "$REPO_ROOT/engine"

# Packages that own `kernels` code, and the one flag that turns it on for both.
KERNEL_PKGS=(-p ot-engine-gpu -p ot-engine-server)
KERNEL_FEATURES=(--features ot-engine-server/kernels)

run_fmt() { cargo fmt --all -- --check; }

run_clippy() {
    cargo clippy --workspace --all-targets --locked -- -D warnings
    cargo clippy "${KERNEL_PKGS[@]}" "${KERNEL_FEATURES[@]}" --all-targets --locked -- -D warnings
}

run_test() {
    cargo test --workspace --locked
    cargo test "${KERNEL_PKGS[@]}" "${KERNEL_FEATURES[@]}" --locked
}

run_doc() {
    RUSTDOCFLAGS="-D warnings" cargo doc --workspace --no-deps --locked
    RUSTDOCFLAGS="-D warnings" cargo doc "${KERNEL_PKGS[@]}" "${KERNEL_FEATURES[@]}" --no-deps --locked
}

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

run_ratchet() { python3 "$REPO_ROOT/scripts/guards/check_rust_lint_ratchet.py"; }

run_kernels() { cargo xtask kernels check; }

case "$gate" in
    fmt) run_fmt ;;
    clippy) run_clippy ;;
    test) run_test ;;
    doc) run_doc ;;
    deny) run_deny ;;
    shear) run_shear ;;
    ratchet) run_ratchet ;;
    kernels) run_kernels ;;
    all)
        run_fmt
        run_clippy
        run_test
        run_doc
        run_deny
        run_shear
        run_ratchet
        run_kernels
        ;;
esac
