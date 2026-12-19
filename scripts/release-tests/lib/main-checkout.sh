#!/bin/bash
# The ONE definition of "the main checkout" for the release tests.
#
# A rehearsal normally runs from a git worktree (`.claude/worktrees/<name>`), and a worktree has
# neither `models/` nor the shared runs folder: both live beside the main checkout. The main
# checkout is the parent of the repository's common git dir (`git rev-parse --git-common-dir`,
# which a worktree shares with it). Outside git, or in a bare layout, the given root stands.

# ot_main_checkout_root [DIR]   prints the main checkout's absolute root (DIR defaults to $PWD)
ot_main_checkout_root() {
    local root="${1:-.}" common=""
    common="$(git -C "$root" rev-parse --path-format=absolute --git-common-dir 2>/dev/null)" || common=""
    if [[ "$common" == */.git ]]; then
        root="${common%/.git}"
    fi
    (cd "$root" 2>/dev/null && pwd) || printf '%s\n' "$root"
}

# ot_checkout_key ROOT   prints the 12 hex digits that tell checkouts apart in a target dir name:
# the start of the sha256 of ROOT's physical absolute path (`pwd -P`, what `git worktree list` prints).
ot_checkout_key() {
    local root
    root="$(cd "$1" 2>/dev/null && pwd -P)" || root="$1"
    printf '%s' "$root" | sha256sum | cut -c1-12
}

# ot_cargo_target_dir NAME [DIR]   prints the kept cargo target dir for the checkout holding DIR
# (default $PWD): `<main>/.claude/tmp/cargo-target/NAME` for the main checkout and
# `<main>/.claude/tmp/cargo-target/NAME-<ot_checkout_key>` for a worktree.
#
# One dir PER CHECKOUT, because cargo's fingerprints include the workspace members' absolute
# paths (doc.rust-lang.org/cargo/guide/build-cache.html): two checkouts on one dir evict each
# other's state and every switch rebuilds the whole workspace (measured: 41 crates, 884 s, the
# same commit). The dir sits under the main checkout so release-tidy.sh finds and removes it.
ot_cargo_target_dir() {
    local name="$1" root main
    root="$(cd "${2:-.}" && pwd -P)"
    main="$(ot_main_checkout_root "$root")"
    main="$(cd "$main" && pwd -P)"
    if [[ "$root" == "$main" ]]; then
        printf '%s\n' "$main/.claude/tmp/cargo-target/$name"
    else
        printf '%s\n' "$main/.claude/tmp/cargo-target/$name-$(ot_checkout_key "$root")"
    fi
}
