#!/bin/bash
# Rust gates for the engine workspace (engine/): fmt, clippy, test, doc, deny.
#
# The one entry point for the pre-commit hooks `engine-*` and for .github/workflows/engine.yml,
# so a hook, CI and a human run the same command. Each arm is one gate of ~/.claude/rules/rust.md:
#
#     scripts/engine-cargo-hook.sh fmt|clippy|test|doc|deny|kernels|all
#
#   fmt     cargo fmt --all -- --check
#   clippy  cargo clippy --workspace --all-targets --locked -- -D warnings
#   test    cargo test --workspace --locked
#   doc     cargo doc --workspace --no-deps --locked, rustdoc warnings denied
#   deny    cargo deny check (licences, bans, sources, advisories)
#   kernels cargo xtask kernels check (committed PTX/cubins, manifests, embeds, feature gate)
#
# Runs from engine/. CARGO_TARGET_DIR defaults to <repo>/.claude/tmp/cargo-target/hooks (never
# into the tree); a lane exports its own. Incremental builds are off (engine/.cargo/config.toml) so the
# target dir stays small. No gate needs a GPU, CUDA or a container.
set -euo pipefail

usage() {
  sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed '$d' | sed 's/^# \{0,1\}//'
}

case "${1:-}" in
  -h | --help | help) usage; exit 0 ;;
  fmt | clippy | test | doc | deny | kernels | all) gate="$1" ;;
  *) usage >&2; exit 2 ;;
esac

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$REPO_ROOT/.claude/tmp/cargo-target/hooks}"
cd "$REPO_ROOT/engine"

run_fmt() { cargo fmt --all -- --check; }

run_clippy() { cargo clippy --workspace --all-targets --locked -- -D warnings; }

run_test() { cargo test --workspace --locked; }

run_doc() { RUSTDOCFLAGS="-D warnings" cargo doc --workspace --no-deps --locked; }

run_deny() {
  command -v cargo-deny >/dev/null || {
    echo "cargo-deny is not installed: cargo install cargo-deny --locked" >&2
    exit 1
  }
  cargo deny check
}

run_kernels() { cargo xtask kernels check; }

case "$gate" in
  fmt) run_fmt ;;
  clippy) run_clippy ;;
  test) run_test ;;
  doc) run_doc ;;
  deny) run_deny ;;
  kernels) run_kernels ;;
  all) run_fmt; run_clippy; run_test; run_doc; run_deny; run_kernels ;;
esac
