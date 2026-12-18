#!/bin/bash
# Build the engine image (engine/Dockerfile.prod). Patched upstream crates are built from the
# crates.io package plus the patch files committed under engine/upstream/patches/ (applied inside
# the build by `cargo xtask upstream vendor`), so by default no host path is involved.
#
#     scripts/engine/engine-image-build.sh [--component <name>] [--tag <image:tag>] [--dry-run] [-- <extra buildx args>]
#     scripts/engine/engine-image-build.sh [--component <name>] --print-build-args
#
# --component picks one image leg from scripts/lib/component-platforms.sh (engine, engine-lite,
# engine-rtx40, engine-rtx50, engine-sm90, engine-sm75): its cargo features and Dockerfile stage
# come from that table (ENGINE_FEATURES is ignored), its cache id carries the component name so
# two legs never share a cargo target dir, and the default tag is opentranscribe-<component>:dev.
#
# While a patch is being developed, a local clone can replace a crate's committed patches:
#
#     ENGINE_PATCH_SCRIPTRS=../scriptrs scripts/engine/engine-image-build.sh
#     ENGINE_PATCH_SPEAKRS=../speakrs  scripts/engine/engine-image-build.sh
#     ENGINE_PATCH_CUDAKIT=../cudakit  scripts/engine/engine-image-build.sh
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
# nothing: scripts/build/docker-build-push.sh builds the release legs with them, so the published
# image and a local one are built from the same arguments.
#
# --dry-run prints the docker command and runs nothing. Docs: engine/README.md, "Patched upstream
# crates".
set -euo pipefail

usage() {
    sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed '$d' | sed 's/^# \{0,1\}//'
}

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# shellcheck source=scripts/lib/component-platforms.sh
source "${REPO_ROOT}/scripts/lib/component-platforms.sh"
component="engine"
explicit_component=0
tag=""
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
        --component)
            component="${2:?--component needs a value}"
            explicit_component=1; shift 2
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

is_engine_component "$component" ||
    {
        echo "engine-image-build: unknown component '$component' (${ENGINE_COMPONENTS[*]})" >&2; exit 2
    }
tag="${tag:-opentranscribe-${component}:dev}"
cache_id="${ENGINE_TARGET_CACHE_ID:-engine-target-${REPO_ROOT}}"
features="${ENGINE_FEATURES:-}"
target=""
if [[ "$component" != engine ]]; then
    cache_id="${cache_id}-${component}"
fi
if ((explicit_component)); then
    features="${ENGINE_FEATURES_FOR[$component]}"
    target="${ENGINE_TARGET_FOR[$component]}"
fi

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
cmd+=(--build-arg "ENGINE_TARGET_CACHE_ID=${cache_id}")
# The runtime stage's `apt-get upgrade` cache key; keyed to the date as for the backend images
# (docker-build-push.sh build_backend_identity_args explains why).
cmd+=(--build-arg "APT_SECURITY_REFRESH=${OT_APT_SECURITY_REFRESH:-$(date -u +%Y-%m-%d)}")
[[ -z "$features" ]] || cmd+=(--build-arg "ENGINE_FEATURES=${features}")
[[ -z "$target" ]] || cmd+=(--target "$target")
[[ -z "${ENGINE_BUILD_JOBS:-}" ]] || cmd+=(--build-arg "ENGINE_BUILD_JOBS=${ENGINE_BUILD_JOBS}")
if ((print_args)); then
    printf '%s\n' "${cmd[@]}"
    exit 0
fi
cmd=(docker buildx build -f engine/Dockerfile.prod --tag "$tag" --load "${cmd[@]}" "${extra[@]}" .)

if ((dry_run)); then
    printf '%s ' "${cmd[@]}"
    echo
    exit 0
fi
cd "$REPO_ROOT"
exec "${cmd[@]}"
