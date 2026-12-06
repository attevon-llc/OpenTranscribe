#!/bin/bash
# Assemble screenshots into a discrete-scene GIF: one frame per scene, per-frame delay.
#
# Usage: capture-gif.sh [--out PATH] [--width N] <scene>[:seconds] [<scene>[:seconds] ...]
#
# A scene is a PNG path (capture each at 1280x800 with capture.py first). Seconds default to
# 2.0 per scene. Output defaults to docs-site/static/img/opentranscribe-workflow.gif, 960 px
# wide. Uses gifsicle -O3 when installed, otherwise the ffmpeg two-pass palette alone.
set -e

usage() {
    sed -n '2,8p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//' >&2
}

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../../.." && pwd)"
OUT="$REPO_ROOT/docs-site/static/img/opentranscribe-workflow.gif"
WIDTH=960
DEFAULT_HOLD=2.0

while [[ $# -gt 0 ]]; do
    case "$1" in
        --out)
            OUT="$2"; shift 2
            ;;
        --width)
            WIDTH="$2"; shift 2
            ;;
        -h | --help)
            usage; exit 0
            ;;
        *) break ;;
    esac
done

if [[ $# -lt 1 ]]; then
    usage
    exit 1
fi

if ! command -v ffmpeg >/dev/null 2>&1; then
    echo "ffmpeg not found" >&2
    exit 1
fi

WORKDIR="$(mktemp -d)"
trap 'rm -rf "$WORKDIR"' EXIT

LIST="$WORKDIR/frames.txt"
: >"$LIST"
last=""
for scene in "$@"; do
    path="${scene%%:*}"
    hold="$DEFAULT_HOLD"
    if [[ "$scene" == *:* ]]; then
        hold="${scene#*:}"
    fi
    if [[ ! -f "$path" ]]; then
        echo "Missing scene: $path" >&2
        exit 1
    fi
    abs="$(cd "$(dirname "$path")" && pwd)/$(basename "$path")"
    printf "file '%s'\nduration %s\n" "$abs" "$hold" >>"$LIST"
    last="$abs"
done
# concat demuxer drops the final duration unless the last file is listed again
printf "file '%s'\n" "$last" >>"$LIST"

mkdir -p "$(dirname "$OUT")"
# Two passes: a single-graph palettegen/paletteuse split drops the first scenes (their frames
# are consumed before the palette exists), so the palette is built first and applied second.
SCALE="scale=${WIDTH}:-1:flags=lanczos"
PALETTE="$WORKDIR/palette.png"
ffmpeg -y -loglevel error -f concat -safe 0 -i "$LIST" \
    -vf "${SCALE},palettegen=stats_mode=full" -frames:v 1 -update 1 "$PALETTE"
ffmpeg -y -loglevel error -f concat -safe 0 -i "$LIST" -i "$PALETTE" \
    -lavfi "${SCALE}[x];[x][1:v]paletteuse=dither=none" -fps_mode vfr -loop 0 "$OUT"

if command -v gifsicle >/dev/null 2>&1; then
    gifsicle -O3 --batch "$OUT"
else
    echo "gifsicle not installed; used the ffmpeg two-pass palette only" >&2
fi

echo "-> $OUT"
ls -lh "$OUT"
