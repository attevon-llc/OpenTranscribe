#!/bin/bash
# Seed or inspect the local BuildKit cache that keeps the ffmpeg compile stages (backend, engine).
#
# `seed` compiles each stage once on the container builder and writes the cache to a directory the
# image builds then import, so a pruned docker build cache never costs the ~40 minute ffmpeg compile
# again. Run it after the ffmpeg version, flags or stage change (`status` says when), or set
# OT_BUILD_FFMPEG_CACHE_SEED=true so `release.sh build` does it. See scripts/lib/ffmpeg-build-cache.sh.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
cd "$REPO_ROOT"
# shellcheck source=scripts/lib/ffmpeg-build-cache.sh
source "$REPO_ROOT/scripts/lib/ffmpeg-build-cache.sh"

usage() {
    cat <<'USAGE'
Usage: scripts/build/ffmpeg-cache.sh <command>

  status   print, per stage, whether the cache exists and matches the current ffmpeg inputs
  seed     (re)build the cache on the container builder (opentranscribe-builder; OT_FFMPEG_CACHE_BUILDER)
  --help   this text

The cache directory is OT_BUILD_CACHE_DIR (default <main checkout>/.build-cache, git-ignored).
USAGE
}

case "${1:-}" in
    status)
        for kind in backend engine; do
            if ffmpeg_cache_current "$kind"; then
                echo "$kind: current ($(ffmpeg_cache_dir "$kind"))"
            elif ffmpeg_cache_ready "$kind"; then
                echo "$kind: STALE, the ffmpeg inputs changed; run: scripts/build/ffmpeg-cache.sh seed"
            else
                echo "$kind: not seeded; run: scripts/build/ffmpeg-cache.sh seed"
            fi
        done
        ;;
    seed) ffmpeg_cache_seed ;;
    help | --help | -h) usage ;;
    *)
        usage >&2
        exit 2
        ;;
esac
