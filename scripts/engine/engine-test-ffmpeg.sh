#!/bin/bash
# Builds (once) and prints the path of the pinned FFmpeg the engine's tests run against.
#
# Usage: scripts/engine/engine-test-ffmpeg.sh
#        scripts/engine/engine-test-ffmpeg.sh -h | --help
#
# The engine's media tests make their fixtures with `-f lavfi -i sine=...`, and the image's
# FFmpeg (the `engine` profile of backend/docker/ffmpeg.sh) has no devices at all. The `test`
# profile is the same pinned release and the same configure flags plus the lavfi device and the
# fixture components (ffmpeg.sh, TEST_FIXTURE_*). It is built by the image's own Dockerfile
# (stage `ffmpeg-test-export`, so the Debian base, compiler and library versions are the
# image's) and unpacked here:
#
#     <main checkout>/.claude/tmp/engine-test-ffmpeg/<first 12 hex of sha256(ffmpeg.sh)>/bin/ffmpeg
#
# The directory is keyed by the script that defines the build, so a changed pin, flag or
# component list builds a new one and an unchanged one is reused by every worktree. The last
# stdout line is the path of bin/ffmpeg: `export OT_ENGINE_TEST_FFMPEG="$(scripts/engine/engine-test-ffmpeg.sh)"`.
# `scripts/engine/engine-cargo-hook.sh test` does that itself when the variable is unset, and CI caches
# the directory on the same key.
#
# Environment: FFMPEG_MAKE_JOBS (parallel make jobs of the build; empty = every core; a shared
# host caps it), OT_ENGINE_TEST_FFMPEG_ROOT (where the keyed directories live). A build needs
# Docker with BuildKit and takes the same time as the engine image's FFmpeg stage; on a shared
# host run it through the heavy-job wrapper.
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

repo="$(git -C "$(dirname "${BASH_SOURCE[0]}")" rev-parse --show-toplevel)"
common="$(git -C "$repo" rev-parse --path-format=absolute --git-common-dir)"
root="${OT_ENGINE_TEST_FFMPEG_ROOT:-$(dirname "$common")/.claude/tmp/engine-test-ffmpeg}"
key="$(sha256sum "$repo/backend/docker/ffmpeg.sh")"
dest="$root/${key:0:12}"
ffmpeg="$dest/bin/ffmpeg"

if [[ ! -x "$ffmpeg" ]]; then
    command -v docker >/dev/null || {
        echo "engine-test-ffmpeg: docker is needed to build the pinned test ffmpeg" >&2
        exit 1
    }
    mkdir -p "$root"
    work="$(mktemp -d "$root/.build.XXXXXX")"
    build=(docker build -f "$repo/engine/docker/Dockerfile" --target ffmpeg-test-export
        --output "type=local,dest=$work")
    [[ -z "${FFMPEG_MAKE_JOBS:-}" ]] || build+=(--build-arg "FFMPEG_MAKE_JOBS=$FFMPEG_MAKE_JOBS")
    echo "engine-test-ffmpeg: building into $dest" >&2
    "${build[@]}" "$repo" >&2
    [[ -x "$work/bin/ffmpeg" ]] || {
        echo "engine-test-ffmpeg: the build left no $work/bin/ffmpeg" >&2
        exit 1
    }
    # Two builds of one key (two worktrees) may race: the first to finish wins, both are identical.
    if [[ -d "$dest" ]]; then rm -rf "$work"; else mv "$work" "$dest"; fi
fi
echo "$ffmpeg"
