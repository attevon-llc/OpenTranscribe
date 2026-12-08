#!/bin/bash
# Runs a cargo command in engine/ against the PATCHED upstream crates, the way the engine image
# builds (engine/docker/Dockerfile; engine/README.md "Patched upstream crates").
#
#   source scripts/lib/engine-patched-cargo.sh
#   engine_patched_cargo <engine dir> <scratch dir> <cargo args...>
#
# `cargo xtask upstream vendor` copies each ledger crate's crates.io package to
# <scratch dir>/current (replaced only when the patched content changed) and
# applies engine/upstream/patches in order (each checked against its pins.toml sha256); every
# vendored crate then reaches Cargo as a command-line [patch], so engine/Cargo.toml and
# engine/.cargo stay untouched. A path patch changes Cargo.lock, so the command runs --offline
# instead of --locked and Cargo.lock is restored afterwards, whatever the command's outcome.
#
# Needed by anything that LOADS the speakrs models: ot-engine-diar refuses a speakrs without the
# U16 patch (src/recipe.rs), so a --locked build against crates.io cannot load them.

engine_patched_cargo() {
    local engine="$1" scratch="$2"
    shift 2
    local staging vendor saved status=0 crate
    local -a patch_args=()
    mkdir -p "$scratch"
    # Vendoring runs from inside the engine dir; a relative path would land there instead.
    scratch="$(cd "$scratch" && pwd)"
    engine="$(cd "$engine" && pwd)"
    staging="$(mktemp -d "${scratch%/}/vendor.XXXXXX")"
    (cd "$engine" && cargo fetch --locked -q &&
        cargo run --locked --offline -q -p xtask -- upstream vendor \
            --registry-src "${CARGO_HOME:-$HOME/.cargo}/registry/src" --out "$staging" >/dev/null) || {
            rm -rf "$staging"
            echo "engine_patched_cargo: vendoring the patched crates failed" >&2
            return 1
        }
    # The vendored tree keeps one path while its content is unchanged, so cargo reuses its build.
    vendor="${scratch%/}/current"
    if [[ -d "$vendor" ]] && diff -rq "$staging" "$vendor" >/dev/null; then
        rm -rf "$staging"
    else
        rm -rf "$vendor"
        mv "$staging" "$vendor"
    fi
    for crate in "$vendor"/*/; do
        [[ -f "${crate}Cargo.toml" ]] || continue
        patch_args+=(--config "patch.crates-io.$(basename "$crate").path=\"${crate%/}\"")
    done
    saved="$(mktemp "${scratch%/}/Cargo.lock.XXXXXX")"
    cp "$engine/Cargo.lock" "$saved"
    # The patch goes right AFTER the subcommand: an external subcommand (cargo-clippy) drops global
    # options placed before it, and nothing may land after a `--` meant for a test binary or lint.
    local sub="$1"
    shift
    (cd "$engine" && cargo --offline "$sub" "${patch_args[@]}" "$@") || status=$?
    cp "$saved" "$engine/Cargo.lock"
    rm -f "$saved"
    return "$status"
}

# Executed rather than sourced (a `timeout` or `env` prefix cannot call a function):
#   scripts/lib/engine-patched-cargo.sh <engine dir> <scratch dir> <cargo args...>
if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    set -euo pipefail
    engine_patched_cargo "$@"
fi
