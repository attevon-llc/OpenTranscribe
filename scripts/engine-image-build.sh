#!/bin/bash
# Build the engine image (engine/docker/Dockerfile). Patched upstream crates are built from the
# crates.io package plus the patch files committed under engine/upstream/patches/ (applied inside
# the build by `cargo xtask upstream vendor`), so by default no host path is involved.
#
#     scripts/engine-image-build.sh [--tag <image:tag>] [--dry-run] [-- <extra buildx args>]
#     scripts/engine-image-build.sh --print-build-args
#
# While a patch is being developed, a local clone can replace a crate's committed patches:
#
#     ENGINE_PATCH_SCRIPTRS=/mnt/nvm/repos/scriptrs scripts/engine-image-build.sh
#     ENGINE_PATCH_SPEAKRS=/mnt/nvm/repos/speakrs  scripts/engine-image-build.sh
#     ENGINE_PATCH_CUDAKIT=/mnt/nvm/repos/cudakit  scripts/engine-image-build.sh
#
# A variable that is set and non-empty must name a git clone (anything else is an error); it
# becomes `--build-context <crate>-src=<path>`, and the branch and commit (with `-dirty` for
# uncommitted changes) go into the image label org.opentranscribe.engine.patched-crates. Unset
# or empty: the committed patches (label empty). Other variables: ENGINE_FEATURES (cargo
# features), ENGINE_BUILD_JOBS (rustc jobs; empty = every core), ENGINE_TARGET_CACHE_ID (the
# BuildKit cache that holds cargo's target dir; default "engine-target-<this checkout's path>", so
# no two checkouts or worktrees share one and a stale crate cannot cross between them).
#
# --print-build-args prints only the --build-context/--build-arg words (one per line) and runs
# nothing: scripts/docker-build-push.sh builds the release legs with them, so the published
# image and a local one are built from the same arguments.
#
# --dry-run prints the docker command and runs nothing. Docs: engine/README.md, "Patched upstream
# crates".
set -euo pipefail

usage() {
    sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed '$d' | sed 's/^# \{0,1\}//'
}

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
tag="opentranscribe-engine:dev"
dry_run=0
print_args=0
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
        --print-build-args)
            print_args=1; shift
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

cmd=()
patched=()
for crate in scriptrs speakrs cudakit; do
    var="ENGINE_PATCH_${crate^^}"
    path="${!var:-}"
    [[ -n "$path" ]] || continue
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
cmd+=(--build-arg "ENGINE_TARGET_CACHE_ID=${ENGINE_TARGET_CACHE_ID:-engine-target-${REPO_ROOT}}")
[[ -z "${ENGINE_FEATURES:-}" ]] || cmd+=(--build-arg "ENGINE_FEATURES=${ENGINE_FEATURES}")
[[ -z "${ENGINE_BUILD_JOBS:-}" ]] || cmd+=(--build-arg "ENGINE_BUILD_JOBS=${ENGINE_BUILD_JOBS}")
if ((print_args)); then
    printf '%s\n' "${cmd[@]}"
    exit 0
fi
cmd=(docker buildx build -f engine/docker/Dockerfile --tag "$tag" --load "${cmd[@]}" "${extra[@]}" .)

if ((dry_run)); then
    printf '%s ' "${cmd[@]}"
    echo
    exit 0
fi
cd "$REPO_ROOT"
exec "${cmd[@]}"
