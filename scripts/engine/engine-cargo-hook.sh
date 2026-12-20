#!/bin/bash
# Rust gates for the engine workspace (engine/): fmt, clippy, test, doc, deny, shear.
#
# The one entry point for the pre-commit hooks `engine-*` and for .github/workflows/engine.yml,
# so a hook, CI and a human run the same command. Each arm is one of the Rust gates:
#
#     scripts/engine/engine-cargo-hook.sh fmt|clippy|check|patched|test|doc|deny|shear|kernels|fixtures|all
#
#   fmt     cargo fmt --all -- --check
#   clippy  cargo clippy --workspace --all-targets --locked -- -D warnings, then the same on every
#           feature leg below
#   check   the builds that ship, warnings denied: cargo clippy --locked -- -D warnings WITHOUT
#           --all-targets, over the workspace, every feature leg below, then every package alone.
#           `clippy` builds the tests too, and a dev-dependency turns features on (`test-fakes`,
#           `test-support`) that keep code alive which is dead in the build an image ships; a
#           package built alone also gets fewer features on its dependencies than the workspace
#           build gives them. Dead code and unused imports of those builds fail here.
#   patched the same lints on the features that only build against the patched upstream crates
#           (`parakeet`, `int8-whisper`, `stream-priority`: PATCHED_LEGS), through
#           `cargo xtask patched clippy`, with and without --all-targets. These are the feature
#           sets the CUDA images build; no other arm compiles them.
#   test    cargo nextest run --workspace --locked, then cargo test --doc --workspace --locked
#           (nextest runs the test binaries in parallel, one process per test, and does not run
#           doctests), then the same pair for two crates with `kernels` on, with
#           OT_ENGINE_TEST_FFMPEG = the pinned FFmpeg's `test` profile (scripts/engine/engine-test-ffmpeg.sh
#           builds it through the engine Dockerfile on first use; needs Docker). Needs cargo-nextest
#           (below); without it the arm exits 4 and runs nothing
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
# The legs are the sets the images build (engine/Dockerfile.prod ENGINE_FEATURES, expanded
# through ot-engine-server/Cargo.toml's `cuda-rtx30`, `cuda` and `cpu`) with `kernels` added where
# an image carries CUDA, minus what needs a patched upstream crate (`parakeet`: scriptrs U1;
# `int8-whisper`: cudakit U14; `stream-priority`: speakrs U22): those build only through
# `cargo xtask patched`, which the `patched` arm runs. Update a leg when those lists change.
#
#   cuda-rtx30,cpu   the default image
#   cuda             the portable CUDA image
#   cpu              the CPU-only image: speakrs on the CPU, native Whisper on the CPU backend
#                    (`whisper-cpu`), no CUDA kernels
#
# Only the `kernels` code is also run by `test` (two crates, on a host with no card); the image
# legs are compiled and linted, since running speakrs needs models.
#
# cargo-nextest pinned: 0.9.152
# The `test` arm needs it: `cargo install cargo-nextest --locked --version 0.9.152` on a host (a
# one-time step), and CI installs the same version through taiki-e/install-action
# (.github/workflows/engine.yml, test_engine_test_gate_nextest.py keeps the two equal). A host
# without it exits 4, NOT MEASURED (the code engine-smoke.sh uses), and never falls back to the
# slower serial `cargo test`, so a missing tool cannot read as a pass.
#
# Target dirs: the lint arms (clippy, check) build in CARGO_TARGET_DIR itself, `patched` in its
# `-patched` sibling, `test` in <dir>/arm-test and each `doc` leg in <dir>/doc-<leg>. Cargo locks a
# target dir for a whole build (doc.rust-lang.org/cargo/guide/build-cache.html), so the arms only
# run at the same time, as the separate pipeline legs 1.1e-lint, 1.1e-test and 1.1e-doc, when each
# owns its dir. A doc leg also needs its own dir because its features change the dependencies'
# fingerprints and every leg writes the same doc/ output: with one shared dir each leg re-documented
# the whole workspace on every run (14.5 of the 21 minutes of leg 1.1e). The dirs sit inside the
# checkout's dir, so `release-tidy.sh` and a CI cache of it cover them. The commands and flags of
# every arm are the same as when they shared one dir.
#
# Runs from engine/. CARGO_TARGET_DIR defaults to a kept dir under the main checkout's
# .claude/tmp/cargo-target/ (never into the tree): `hooks` for the main checkout and
# `hooks-<12 hex of the sha256 of the worktree's root>` for a worktree (ot_cargo_target_dir in
# scripts/release-tests/lib/main-checkout.sh). One dir per checkout, because cargo's fingerprints
# include the workspace members' absolute paths (doc.rust-lang.org/cargo/guide/build-cache.html):
# two checkouts on one dir evict each other and each switch rebuilt all 41 crates (884 s, the same
# commit). A lane exports its own; `release-tidy.sh --yes` at the wave end removes the dirs of
# checkouts that no longer exist. Incremental builds are off (engine/.cargo/config.toml) so the
# target dir stays small. No gate needs a GPU, CUDA or a container.
set -euo pipefail

usage() {
    sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed '$d' | sed 's/^# \{0,1\}//'
}

case "${1:-}" in
    -h | --help | help)
        usage; exit 0
        ;;
    fmt | clippy | check | patched | test | doc | deny | shear | kernels | fixtures | all) gate="$1" ;;
    *)
        usage >&2; exit 2
        ;;
esac

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# shellcheck source=scripts/release-tests/lib/main-checkout.sh
source "$REPO_ROOT/scripts/release-tests/lib/main-checkout.sh"
export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$(ot_cargo_target_dir hooks "$REPO_ROOT")}"
# The checkout's target dir, kept: the arms that run beside each other (pipeline legs 1.1e-lint,
# 1.1e-test, 1.1e-doc) each build in a dir of their own under it (header, "Target dirs"), because
# cargo holds a lock on a target dir for a whole build and a second dir is how two arms overlap.
TARGET_ROOT="$CARGO_TARGET_DIR"
cd "$REPO_ROOT/engine"

# The version the header pins (the test file reads the header line, so the two cannot differ).
NEXTEST_VERSION="$(sed -n 's/^# cargo-nextest pinned: //p' "$REPO_ROOT/scripts/engine/engine-cargo-hook.sh")"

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
# LEG_SLUG is the leg's text with every run of other characters made one `_`: a stable name for
# the per-leg target dir (bash only, so the stubbed gate tests need no extra tool).
each_leg() {
    local leg
    local -a args
    for leg in "${FEATURE_LEGS[@]}"; do
        read -ra args <<<"$leg"
        echo "== feature leg: $leg" >&2
        LEG_SLUG="${leg//[^A-Za-z0-9]/_}"
        "$@" "${args[@]}"
    done
}

run_fmt() { cargo fmt --all -- --check; }

clippy_leg() { cargo clippy "$@" --all-targets --locked -- -D warnings; }

run_clippy() {
    cargo clippy --workspace --all-targets --locked -- -D warnings
    each_leg clippy_leg
}

# The legs that need engine/upstream/patches (header): what the CUDA images build
# (ot-engine-server's `cuda-image`), plus the Parakeet backend of ot-engine-asr alone.
PATCHED_LEGS=(
    "-p ot-engine-asr --features parakeet"
    "-p ot-engine-server --features cuda-rtx30,cpu"
    "-p ot-engine-server --features cuda"
)

shipped_leg() { cargo clippy "$@" --locked -- -D warnings; }

# Every workspace member, one per line.
workspace_packages() {
    cargo tree --workspace --depth 0 --prefix none --locked | awk 'NF { print $1 }' | sort -u
}

run_check() {
    local pkg
    shipped_leg --workspace
    each_leg shipped_leg
    while read -r pkg; do
        echo "== package alone: $pkg" >&2
        shipped_leg -p "$pkg"
    done < <(workspace_packages)
}

# `cargo xtask patched` rewrites Cargo.lock in place (a path patch always changes it) and puts it
# back afterwards. In this tree that window is visible to every leg and hook running beside it: a
# pipeline run saw `M engine/Cargo.lock`, failed three commit hooks and stopped starting legs
# (D-020). So the arm runs in a private copy of the engine workspace under
# .claude/tmp/engine-patched-work, kept between runs (rsync keeps mtimes, so cargo rebuilds only
# what changed) with its own target dir: the shared checkout is never written.
sync_patched_workspace() {
    local work="$1" entry name
    mkdir -p "$work/engine"
    rsync -a --delete --exclude target --exclude .cargo/patches.local.toml \
        "$REPO_ROOT/engine/" "$work/engine/"
    # Some build scripts and tests read files outside engine/ by a relative path (the ffmpeg
    # recipe, the benchmark corpus lists): every other top-level entry is a link to the real one.
    for entry in "$REPO_ROOT"/*; do
        name="$(basename "$entry")"
        [[ "$name" == engine ]] || ln -sfn "$entry" "$work/$name"
    done
}

run_patched() {
    local leg work="$REPO_ROOT/.claude/tmp/engine-patched-work"
    local -a args
    sync_patched_workspace "$work"
    (
        cd "$work/engine"
        export CARGO_TARGET_DIR="${CARGO_TARGET_DIR}-patched"
        for leg in "${PATCHED_LEGS[@]}"; do
            read -ra args <<<"$leg"
            echo "== patched leg: $leg" >&2
            cargo --locked xtask patched clippy "${args[@]}" -- -D warnings
            cargo --locked xtask patched clippy "${args[@]}" --all-targets -- -D warnings
        done
    )
}

# The media tests make their fixtures with the pinned FFmpeg's `test` profile (lavfi device and
# fixture components; backend/docker/ffmpeg.sh), built once through the image's Dockerfile and
# found by key: an unset OT_ENGINE_TEST_FFMPEG is resolved here, a set one is the caller's choice.
# nextest is a cargo subcommand: cargo finds it as `cargo-nextest` on PATH.
require_nextest() {
    command -v cargo-nextest >/dev/null || {
        echo "NOT MEASURED: cargo-nextest is not installed, so the engine tests did not run." >&2
        echo "Install the pinned version (script header): cargo install cargo-nextest --locked --version $NEXTEST_VERSION" >&2
        exit 4
    }
}

# One test leg: nextest for the tests, `cargo test --doc` for the doctests nextest cannot run.
test_leg() {
    cargo nextest run "$@" --locked
    cargo test --doc "$@" --locked
}

run_test() {
    require_nextest
    if [[ -z "${OT_ENGINE_TEST_FFMPEG:-}" ]]; then
        OT_ENGINE_TEST_FFMPEG="$("$REPO_ROOT/scripts/engine/engine-test-ffmpeg.sh")"
        export OT_ENGINE_TEST_FFMPEG
    fi
    CARGO_TARGET_DIR="$TARGET_ROOT/arm-test" test_leg --workspace
    CARGO_TARGET_DIR="$TARGET_ROOT/arm-test" test_leg "${KERNEL_PKGS[@]}" "${KERNEL_FEATURES[@]}"
}

# One dir per doc leg ($LEG_SLUG, set by each_leg; header, "Target dirs").
doc_leg() { RUSTDOCFLAGS="-D warnings" CARGO_TARGET_DIR="$TARGET_ROOT/doc-$LEG_SLUG" cargo doc "$@" --no-deps --locked; }

run_doc() {
    LEG_SLUG=workspace doc_leg --workspace
    each_leg doc_leg
}

run_deny() {
    command -v cargo-deny >/dev/null || {
        echo "cargo-deny is not installed: cargo install cargo-deny --locked" >&2
        exit 1
    }
    # The three ENGINE_DENY_* knobs exist so a test can point the same function at a planted
    # workspace (backend/tests/unit/tooling/test_engine_deny_gate.py); unset, it is the real gate.
    local -a global checks
    read -ra global <<<"${ENGINE_DENY_ARGS-}"
    read -ra checks <<<"${ENGINE_DENY_CHECKS-}"
    (cd "${ENGINE_DENY_DIR:-.}" && cargo deny "${global[@]}" check "${checks[@]}")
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
    check) run_check ;;
    patched) run_patched ;;
    test) run_test ;;
    doc) run_doc ;;
    deny) run_deny ;;
    shear) run_shear ;;
    kernels) run_kernels ;;
    fixtures) run_fixtures ;;
    all)
        run_fmt
        run_clippy
        run_check
        run_patched
        run_test
        run_doc
        run_deny
        run_shear
        run_kernels
        run_fixtures
        ;;
esac
