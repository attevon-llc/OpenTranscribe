#!/usr/bin/env bash
# Docs shots group "mic": a live session needs a microphone, so the browser gets a fake one.
# Shot: live-session.
#
# Setup writes .claude/tmp/docs-screenshots/<project>/mic.env with the Chromium launch switches
# (--use-fake-ui-for-media-stream, --use-fake-device-for-media-stream and
# --use-file-for-fake-audio-capture=<wav>) and a neutral speech sample (DOCS_MIC_WAV, default
# backend/tests/fixtures/media/fox_speech.wav, a 16-bit PCM clip). The capture run reads
# DOCS_CHROMIUM_ARGS from that file. Nothing touches the stack beyond checking that it is up.
# --undo removes the file.
# Usage: mic.sh [--undo] [--dry-run]
GROUP=mic
set -euo pipefail
# shellcheck source=_common.sh
source "$(dirname "${BASH_SOURCE[0]}")/_common.sh"

ENV_FILE="$STATE_DIR/mic.env"
WAV=${DOCS_MIC_WAV:-$ROOT/backend/tests/fixtures/media/fox_speech.wav}

setup() {
    require_fresh_stack
    [ "$DRY" = 1 ] || [ -f "$WAV" ] || die "speech sample not found: $WAV"
    run mkdir -p "$STATE_DIR"
    if [ "$DRY" = 1 ]; then
        echo "+ write $ENV_FILE: DOCS_CHROMIUM_ARGS='--use-fake-ui-for-media-stream --use-fake-device-for-media-stream --use-file-for-fake-audio-capture=$WAV'"
    else
        printf "DOCS_CHROMIUM_ARGS='--use-fake-ui-for-media-stream --use-fake-device-for-media-stream --use-file-for-fake-audio-capture=%s'\n" "$WAV" >"$ENV_FILE"
    fi
}

undo() {
    run rm -f "$ENV_FILE"
}

main
