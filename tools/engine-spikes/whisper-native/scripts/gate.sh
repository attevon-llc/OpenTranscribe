#!/usr/bin/env bash
# Rust gates of the native Whisper spike crate, as the pre-commit hooks run them.
#
# Usage: tools/engine-spikes/whisper-native/scripts/gate.sh fmt|clippy|test|doc|deny|shear|all
#
# Builds into $CARGO_TARGET_DIR, defaulting to <main checkout>/.claude/tmp/cargo-target/
# whisper-native-<checkout key> (outside the tracked tree; git's common dir resolves the main
# checkout from a worktree too). The key is per checkout because the tests find their fixtures
# through env!("CARGO_MANIFEST_DIR"), which is compiled in: one target dir shared by every
# worktree let cargo reuse a test binary built in a removed worktree, and its fixture paths
# no longer existed. `clippy`, `test` and `doc` cover the `cuda` feature as well: it builds
# without a CUDA toolkit (cudakit loads the driver at run time) and its GPU tests are
# #[ignore]d for the coordinator's M0-N leg.
set -euo pipefail

self="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/$(basename "${BASH_SOURCE[0]}")"
usage() { sed -n '2,13p' "$self" | sed 's/^# \{0,1\}//'; }

crate_dir="$(dirname "$(dirname "$self")")"
common="$(git -C "$crate_dir" rev-parse --path-format=absolute --git-common-dir)"
checkout_key="$(printf '%s' "$crate_dir" | sha256sum | cut -c1-12)"
export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$(dirname "$common")/.claude/tmp/cargo-target/whisper-native-${checkout_key}}"
cd "$crate_dir"

run() {
    case "$1" in
        fmt) cargo fmt --all -- --check ;;
        clippy) cargo clippy --locked --all-targets --all-features -- -D warnings ;;
        test) cargo test --locked --all-features ;;
        doc) RUSTDOCFLAGS="-D warnings" cargo doc --locked --no-deps --all-features ;;
        deny) cargo deny --locked check ;;
        shear) cargo shear --locked --deny-warnings ;;
        *)
            usage; return 2
            ;;
    esac
}

case "${1:-}" in
    -h | --help) usage ;;
    all) for g in fmt clippy test doc deny shear; do run "$g"; done ;;
    *) run "${1:-}" ;;
esac
