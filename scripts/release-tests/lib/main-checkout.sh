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
