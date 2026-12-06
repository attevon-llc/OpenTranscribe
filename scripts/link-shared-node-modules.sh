#!/bin/bash
# Gives a worktree's frontend the packages of another checkout's node_modules without `npm ci`.
#
# Usage: scripts/link-shared-node-modules.sh SHARED_NODE_MODULES
#        scripts/link-shared-node-modules.sh -h | --help
#
# Creates frontend/node_modules in this checkout as a real directory holding one symlink per
# installed package (and `.bin`) of SHARED_NODE_MODULES, then runs `svelte-kit sync`.
#
# Why not one symlink for the whole directory: SvelteKit 3 writes its generated parent
# tsconfig into node_modules (`node_modules/$app/tsconfig.json`, which the project's
# tsconfig.json extends) with paths relative to that file (`../../src/lib`,
# `../../.svelte-kit/types`). Through a symlinked node_modules they resolve into the OTHER
# checkout, so svelte-check types this checkout's routes against the other checkout's $lib:
# `svelte-kit sync` warns `"paths" was overwritten` and the noUncheckedIndexedAccess ratchet
# (guard-nuia) reports errors that are not in this tree. `$app` and the tool caches
# (`.vite`, `.cache`, `.vitest-cache`, `.vite-temp`) therefore stay local; only packages
# are shared. See write_tsconfig/index.js (write_parent_tsconfig) in @sveltejs/kit 3.
set -euo pipefail

usage() { sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed '$d' | sed 's/^# \{0,1\}//'; }

case "${1:-}" in
    -h | --help)
        usage; exit 0
        ;;
    "")
        usage >&2; exit 2
        ;;
esac
(($# == 1)) || {
    usage >&2; exit 2
}

shared="$(realpath -e "$1")"
repo="$(git -C "$(dirname "${BASH_SOURCE[0]}")" rev-parse --show-toplevel)"
target="$repo/frontend/node_modules"

if [[ ! -L "$target" && "$shared" == "$(realpath -m "$target")" ]]; then
    echo "link-shared-node-modules: $shared is this checkout's own node_modules" >&2
    exit 2
fi
if [[ -L "$target" ]]; then
    rm "$target" # the old whole-directory link; the shared directory itself is untouched
elif [[ -e "$target" ]]; then
    echo "link-shared-node-modules: $target exists and is not a symlink; remove it first" >&2
    exit 2
fi
mkdir "$target"

shopt -s nullglob dotglob
for entry in "$shared"/*; do
    name="$(basename "$entry")"
    case "$name" in
        '$app' | .cache | .vite | .vite-temp | .vitest-cache | .package-lock.json) continue ;;
    esac
    ln -s "$entry" "$target/$name"
done

(cd "$repo/frontend" && npx svelte-kit sync)
echo "link-shared-node-modules: $target links $(find "$target" -maxdepth 1 -type l | wc -l) entries of $shared"
