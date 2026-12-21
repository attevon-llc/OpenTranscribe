#!/bin/bash
# Create, inspect and remove lane worktrees (.claude/worktrees/<lane>) that share the main checkout's dependencies.
#
# Usage: scripts/dev/lane-worktree.sh add <lane> <branch> [base]
#        scripts/dev/lane-worktree.sh status [--stalled MIN] [lane ...]
#        scripts/dev/lane-worktree.sh remove <lane>
#        scripts/dev/lane-worktree.sh -h | --help
#
#   add     worktree .claude/worktrees/<lane> on a new branch cut from [base] (default: the current branch of
#           the main checkout), then backend/venv and docs-site/node_modules as symlinks to the main checkout
#           and frontend/node_modules as per-package links (scripts/dev/link-shared-node-modules.sh, which
#           also runs `svelte-kit sync`). Copies the main checkout's type-check caches (.mypy_cache and
#           the scripts mypy cache) and the two commit-guard caches that hold for any path
#           (scripts/guards/_verdict_cache.py), so the lane's first commit does not check from nothing,
#           and refreshes the new index. No install runs. Refuses when run from inside a worktree.
#   status  per lane worktree: minutes since the last file edit, processes whose cwd is inside it, dirty
#           files and the head commit. --stalled MIN prints only lanes idle for MIN minutes with no process.
#   remove  `git worktree remove` then `git branch -d`. Refuses a dirty worktree and a branch that is not
#           merged into the main checkout's HEAD (and leaves the worktree in place then); never forces.
#
# Why per-package links for the frontend: a whole-directory symlink makes knip resolve files to the main
# checkout and report hundreds of false findings; per-package links measured 0 findings, the same as a
# hard-link copy, and need no copy of 400 packages.
#
# Exit: 0 ok, 2 misuse or refused.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root="$(git -C "$here" rev-parse --show-toplevel)"
# shellcheck source=../lib/log.sh
source "$root/scripts/lib/log.sh"
# shellcheck source=../lib/model-cache-dir.sh
source "$root/scripts/lib/model-cache-dir.sh"

usage() { sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed '$d' | sed 's/^# \{0,1\}//'; }

main="$(model_cache_main_root "$root")"
lanes_dir="$main/.claude/worktrees"

# A lane's first commit otherwise type-checks from nothing (mypy 48 s and scripts mypy 80 s cold,
# 10 s and 3 s from a copy). mypy re-validates every entry of a copied cache by size, mtime and
# hash. Its caches are SQLite, so they are copied with the online backup API
# (https://docs.python.org/3/library/sqlite3.html#sqlite3.Connection.backup): a copy taken while a
# commit writes them is still consistent. A cache that cannot be copied whole is left out.
seed_cache() {
    python3 - "$1" "$2" <<'PY'
import shutil, sqlite3, sys
from contextlib import closing
from pathlib import Path

source, target = Path(sys.argv[1]), Path(sys.argv[2])
partial = target.with_name(target.name + '.seeding')
try:
    for path in source.rglob('*'):
        out = partial / path.relative_to(source)
        if path.is_dir():
            out.mkdir(parents=True, exist_ok=True)
        elif path.name != 'lock' and not path.name.endswith(('.db-wal', '.db-shm', '.db-journal')):
            out.parent.mkdir(parents=True, exist_ok=True)
            if path.suffix != '.db':
                shutil.copy2(path, out)
                continue
            with closing(sqlite3.connect(f'{path.as_uri()}?mode=ro', uri=True)) as src:
                with closing(sqlite3.connect(out)) as dst:
                    src.backup(dst)
    partial.rename(target)
except (OSError, sqlite3.Error) as exc:
    shutil.rmtree(partial, ignore_errors=True)
    sys.exit(str(exc))
PY
}

in_worktree() { [[ "$(git -C "$root" rev-parse --absolute-git-dir)" != "$(git -C "$root" rev-parse --path-format=absolute --git-common-dir)" ]]; }

cmd_add() {
    (($# >= 2 && $# <= 3)) || {
        usage >&2; exit 2
    }
    local lane="$1" branch="$2" base="${3:-}" wt="$lanes_dir/$1" d
    [[ "$lane" =~ ^[A-Za-z0-9._-]+$ ]] || {
        log_error "lane '$lane' is not a plain name"; exit 2
    }
    in_worktree && {
        log_error "run this from the main checkout ($main), not from a worktree"; exit 2
    }
    [[ -n "$base" ]] || base="$(git -C "$main" branch --show-current)"
    [[ -n "$base" ]] || {
        log_error "the main checkout has no current branch; give a base"; exit 2
    }
    [[ ! -e "$wt" ]] || {
        log_error "$wt already exists"; exit 2
    }
    git -C "$main" worktree add -q "$wt" -b "$branch" "$base"
    for d in backend/venv docs-site/node_modules; do ln -s "$main/$d" "$wt/$d"; done
    [[ -x "$wt/scripts/dev/link-shared-node-modules.sh" ]] ||
        {
            log_error "$base has no scripts/dev/link-shared-node-modules.sh; frontend dependencies not linked"; exit 2
        }
    (cd "$wt" && timeout 300 scripts/dev/link-shared-node-modules.sh "$main/frontend/node_modules" >/dev/null) ||
        log_error "frontend dependency link or svelte-kit sync failed in $lane"
    for d in .mypy_cache .cache/ot-guards/scripts-mypy; do
        [[ -d "$main/$d" ]] || continue
        mkdir -p "$(dirname "$wt/$d")"
        seed_cache "$main/$d" "$wt/$d" || log_error "could not copy $d; $lane starts cold"
    done
    # Keyed by repo-relative path and content; the writer replaces them whole, so a plain copy
    # is never half a file.
    for d in .cache/ot-guards/markdown.json .cache/ot-guards/vulture.json; do
        [[ -f "$main/$d" ]] || continue
        mkdir -p "$(dirname "$wt/$d")"
        cp "$main/$d" "$wt/$d" || log_error "could not copy $d; $lane starts cold"
    done
    # A fresh index is "racily clean": every `git diff` (pre-commit runs two per hook) re-hashes
    # the tree until something writes the refreshed stat data back.
    git -C "$wt" update-index -q --refresh
    echo "$lane ready at $(git -C "$wt" rev-parse --short HEAD) on $branch"
}

cmd_status() {
    local stalled="" lane d now last idle procs dirty head c
    if [[ "${1:-}" == --stalled ]]; then
        stalled="${2:?--stalled needs minutes}"; shift 2
    fi
    local lanes=("$@")
    if ((${#lanes[@]} == 0)); then
        mapfile -t lanes < <(git -C "$main" worktree list --porcelain |
            awk -v p="$lanes_dir/" 'index($2, p) == 1 {sub(p, "", $2); print $2}')
    fi
    now="$(date +%s)"
    local cwds=()
    mapfile -t cwds < <(for p in /proc/[0-9]*; do readlink "$p/cwd" 2>/dev/null || true; done)
    for lane in "${lanes[@]}"; do
        d="$lanes_dir/$lane"
        [[ -d "$d" ]] || continue
        last="$(timeout 30 find "$d" \( -name node_modules -o -name target -o -name .git \) -prune -o -type f -printf '%T@\n' 2>/dev/null |
            sort -n | tail -1 || true)"
        last="${last:-0}"
        idle=$(((now - ${last%.*}) / 60))
        procs=0
        for c in "${cwds[@]}"; do [[ "$c" == "$d"* ]] && procs=$((procs + 1)); done
        dirty="$(git -C "$d" status --porcelain 2>/dev/null | wc -l)"
        head="$(git -C "$d" log -1 --format='%h %s' 2>/dev/null | cut -c1-60)"
        if [[ -n "$stalled" ]]; then
            ((idle >= stalled && procs == 0)) && echo "STALLED $lane idle=${idle}min dirty=$dirty head=$head"
        else
            printf '%-14s idle=%4smin procs=%-3s dirty=%-3s %s\n' "$lane" "$idle" "$procs" "$dirty" "$head"
        fi
    done
    return 0
}

cmd_remove() {
    (($# == 1)) || {
        usage >&2; exit 2
    }
    local wt="$lanes_dir/$1" branch
    [[ -d "$wt" ]] || {
        log_error "no worktree $wt"; exit 2
    }
    branch="$(git -C "$wt" branch --show-current)"
    if [[ -n "$branch" ]] && ! git -C "$main" merge-base --is-ancestor "$branch" HEAD; then
        {
            log_error "branch $branch is not merged into $(git -C "$main" branch --show-current); worktree kept"; exit 2
        }
    fi
    git -C "$main" worktree remove "$wt"
    [[ -z "$branch" ]] || git -C "$main" branch -d "$branch"
    echo "removed $1${branch:+ and branch $branch}"
}

case "${1:-}" in
    add)
        shift
        cmd_add "$@"
        ;;
    status)
        shift
        cmd_status "$@"
        ;;
    remove)
        shift
        cmd_remove "$@"
        ;;
    -h | --help)
        usage; exit 0
        ;;
    *)
        usage >&2; exit 2
        ;;
esac
