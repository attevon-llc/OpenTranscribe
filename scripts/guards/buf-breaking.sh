#!/bin/bash
# buf breaking: the ot-engine contract (engine/proto) against the merge base of this branch.
#
# A change an old client cannot read safely is a new contract major (the rules at the top of
# engine/proto/ot_engine/v1/engine.proto). `buf breaking` (FILE rules, engine/proto/buf.yaml) finds
# those changes mechanically by comparing the working tree with the module as it was at the
# common ancestor of HEAD and a base ref. Docs: https://buf.build/docs/breaking/
#
# Usage: scripts/guards/buf-breaking.sh [-h|--help]
#
# The contract is first published with v0.8.0, so there is nothing to stay compatible with until a
# release tag (v<digits>...) carries engine/proto: until then the script reports that and exits 0,
# and renames made before the first release (the STANDARD-lint rename of v0.8.0) are not breaking
# changes. This follows buf's own model: breaking detection compares against a published
# baseline, never against work in progress (https://buf.build/docs/breaking/overview/).
# Setting BUF_BREAKING_BASE skips that check and compares against the given ref.
#
# The base ref is, first match wins:
#   $BUF_BREAKING_BASE         any ref `git merge-base` accepts, e.g. origin/release/v0.8.0
#   origin/$GITHUB_BASE_REF    set by GitHub Actions on a pull request
#   the upstream of the current branch (@{u})
#   origin/master
#
# Exit codes: 0 no breaking change, or no baseline exists (no release tag and not the base ref
# carries engine/proto yet: a contract that was never published cannot break); 1 breaking changes found;
# 2 environment error (no buf on PATH, no resolvable base ref, not a git checkout).
set -euo pipefail

MODULE="engine/proto"

usage() {
    sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed '$d' | sed 's/^# \{0,1\}//'
}

case "${1:-}" in
    -h | --help)
        usage
        exit 0
        ;;
    "") ;;
    *)
        usage >&2
        exit 2
        ;;
esac

command -v buf >/dev/null || {
    echo "buf-breaking: buf is not on PATH (the buf-breaking pre-commit hook installs it)" >&2
    exit 2
}
REPO_ROOT="$(git rev-parse --show-toplevel)"
cd "$REPO_ROOT"

published=0
while read -r tag; do
    if git cat-file -e "$tag:$MODULE/buf.yaml" 2>/dev/null; then
        published=1
        break
    fi
done < <(git tag --list 'v[0-9]*')
if [[ "$published" -eq 0 && -z "${BUF_BREAKING_BASE:-}" ]]; then
    echo "buf-breaking: no release tag carries $MODULE; the contract is first published with v0.8.0, nothing to compare"
    exit 0
fi

base_ref=""
if [[ -n "${BUF_BREAKING_BASE:-}" ]]; then
    base_ref="$BUF_BREAKING_BASE"
elif [[ -n "${GITHUB_BASE_REF:-}" ]]; then
    base_ref="origin/$GITHUB_BASE_REF"
elif upstream="$(git rev-parse --abbrev-ref '@{u}' 2>/dev/null)"; then
    base_ref="$upstream"
else
    base_ref="origin/master"
fi

if ! merge_base="$(git merge-base HEAD "$base_ref" 2>/dev/null)"; then
    echo "buf-breaking: cannot resolve a merge base with '$base_ref' (shallow clone? set BUF_BREAKING_BASE)" >&2
    exit 2
fi

if ! git cat-file -e "$merge_base:$MODULE/buf.yaml" 2>/dev/null; then
    echo "buf-breaking: $MODULE does not exist at the merge base with $base_ref (${merge_base:0:9}); nothing to compare"
    exit 0
fi

echo "buf-breaking: $MODULE against $base_ref at ${merge_base:0:9}"
exec buf breaking "$MODULE" --against ".git#ref=$merge_base,subdir=$MODULE"
