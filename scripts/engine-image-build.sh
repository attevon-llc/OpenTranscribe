#!/bin/bash
# Build the engine image (engine/docker/Dockerfile), with patched upstream crates taken from
# local clones as named build contexts (owner decision 2026-12-05: local repos, no published fork).
#
#     scripts/engine-image-build.sh [--tag <image:tag>] [--dry-run] [-- <extra buildx args>]
#
# One variable per patched crate names its clone:
#
#     ENGINE_PATCH_SCRIPTRS   default /mnt/nvm/repos/scriptrs
#     ENGINE_PATCH_SPEAKRS    default /mnt/nvm/repos/speakrs
#
# A crate whose variable is set to the EMPTY string, or whose default clone does not exist, is not
# patched: the image then builds it from crates.io. A variable pointing at something that is not a
# git clone is an error. Each used clone becomes `--build-context <crate>-src=<path>`; the branch
# and commit (with `-dirty` for uncommitted changes) go into the image label
# org.opentranscribe.engine.patched-crates. Other variables: ENGINE_FEATURES (cargo features).
#
# CI cannot see local clones, so it never uses this script (.github/workflows/engine.yml).
# --dry-run prints the docker command and runs nothing. Docs: engine/README.md.
set -euo pipefail

usage() {
    sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed '$d' | sed 's/^# \{0,1\}//'
}

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
tag="opentranscribe-engine:dev"
dry_run=0
extra=()
while (($#)); do
    case "$1" in
        -h | --help)
            usage; exit 0
            ;;
        --tag)
            tag="${2:?--tag needs a value}"; shift 2
            ;;
        --dry-run)
            dry_run=1; shift
            ;;
        --)
            shift
            extra=("$@"); break
            ;;
        *)
            usage >&2; exit 2
            ;;
    esac
done

cmd=(docker buildx build -f engine/docker/Dockerfile --tag "$tag" --load)
patched=()
for crate in scriptrs speakrs; do
    var="ENGINE_PATCH_${crate^^}"
    # `${!var+x}` tells "set to empty" (opt out) from "unset" (use the default clone).
    if [[ -n "${!var+x}" ]]; then path="${!var}"; else path="/mnt/nvm/repos/${crate}"; fi
    [[ -n "$path" ]] || continue
    if [[ -z "${!var+x}" && ! -d "$path" ]]; then continue; fi
    git -C "$path" rev-parse --git-dir >/dev/null 2>&1 ||
        {
            echo "engine-image-build: $path ($var) is not a git clone" >&2; exit 1
        }
    branch="$(git -C "$path" symbolic-ref --short -q HEAD || echo detached)"
    rev="$(git -C "$path" rev-parse --short=12 HEAD)"
    [[ -z "$(git -C "$path" status --porcelain)" ]] || rev="${rev}-dirty"
    cmd+=(--build-context "${crate}-src=${path}")
    patched+=("${crate}=${branch}@${rev}")
done
if ((${#patched[@]})); then
    joined="$(
        IFS=,
        echo "${patched[*]}"
    )"
    cmd+=(--build-arg "ENGINE_PATCHED_CRATES=${joined}")
fi
[[ -z "${ENGINE_FEATURES:-}" ]] || cmd+=(--build-arg "ENGINE_FEATURES=${ENGINE_FEATURES}")
cmd+=("${extra[@]}" .)

if ((dry_run)); then
    printf '%s ' "${cmd[@]}"
    echo
    exit 0
fi
cd "$REPO_ROOT"
exec "${cmd[@]}"
