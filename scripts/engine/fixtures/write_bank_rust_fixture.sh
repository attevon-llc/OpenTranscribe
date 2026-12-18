#!/usr/bin/env bash
#
# Rewrites backend/tests/fixtures/speaker_bank/rust_written.safetensors from the Rust writer.
#
#   scripts/engine_fixtures/write_bank_rust_fixture.sh
#
# Run when the speaker bank's container format changes (engine/crates/ot-engine-diar/src/bank),
# then commit the fixture: backend/tests/unit/tooling/test_speaker_bank_rust_format.py reads it from
# Python. The writer is the `bank_format` test itself with OT_BANK_FIXTURE_WRITE=1, so the file
# is checked against the logical content in the same run. Needs cargo only (no GPU, no models).
set -euo pipefail

case "${1:-}" in
    -h | --help)
        sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed '$d; s/^# \{0,1\}//'
        exit 0
        ;;
    "") ;;
    *)
        echo "write_bank_rust_fixture.sh takes no arguments" >&2
        exit 2
        ;;
esac

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$REPO_ROOT/.claude/tmp/cargo-target/hooks}"
cd "$REPO_ROOT/engine"
OT_BANK_FIXTURE_WRITE=1 cargo test --locked -p ot-engine-diar --test bank_format -- \
    --exact the_rust_written_fixture_holds_the_logical_content
git -C "$REPO_ROOT" status --short -- backend/tests/fixtures/speaker_bank/rust_written.safetensors
