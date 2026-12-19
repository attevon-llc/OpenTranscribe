#!/bin/bash
# The docs-build pre-push hook and CI step: a Docusaurus production build of docs-site/.
#
# Usage: scripts/build/docs-build.sh
#        scripts/build/docs-build.sh -h | --help
#
# Dependencies, in this order (never an install inside a linked git worktree: owner rule, every
# worktree shares the main checkout's dependencies):
#   1. docs-site/node_modules exists                      -> use it.
#   2. this is a linked worktree and a shared node_modules exists (OT_SHARED_DOCS_NODE_MODULES,
#      else <main checkout>/docs-site/node_modules)       -> link it with
#                                                           scripts/dev/link-shared-node-modules.sh.
#   3. this is a linked worktree and there is none        -> skip with a message, exit 0 (the
#                                                           main checkout's push run and CI build);
#      in a whole-tree run (OT_PRECOMMIT_ALL_FILES=1, set by safe-precommit.sh for --all-files)
#      exit 4, NOT MEASURED: a wave leg must not report a build it skipped as green.
#   4. the main checkout or CI                            -> `npm ci --ignore-scripts`; CI's
#      pre-push setup never installs docs-site, so this fallback is what keeps the build covered.
set -euo pipefail

usage() { sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed '$d' | sed 's/^# \{0,1\}//'; }

case "${1:-}" in
    -h | --help)
        usage; exit 0
        ;;
    "") ;;
    *)
        usage >&2; exit 2
        ;;
esac

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo="$(git -C "$here" rev-parse --show-toplevel)"
common="$(git -C "$here" rev-parse --path-format=absolute --git-common-dir)"
main="$(dirname "$common")"

cd "$repo/docs-site"
if [[ ! -d node_modules ]]; then
    if [[ "$repo" != "$main" ]]; then
        shared="${OT_SHARED_DOCS_NODE_MODULES:-$main/docs-site/node_modules}"
        if [[ ! -d "$shared" ]]; then
            echo "docs-build: skipped. $repo is a linked worktree with no docs-site/node_modules and" \
                "no shared one at $shared (set OT_SHARED_DOCS_NODE_MODULES). Worktrees never run" \
                "npm ci; the main checkout's push run and CI build the docs." >&2
            if [[ "${OT_PRECOMMIT_ALL_FILES:-}" == 1 ]]; then
                echo "docs-build: NOT MEASURED in a whole-tree run (exit 4): nothing was built." >&2
                exit 4
            fi
            exit 0
        fi
        "$here/../dev/link-shared-node-modules.sh" --package-dir docs-site "$shared"
    else
        npm ci --ignore-scripts
    fi
fi
npm run build
