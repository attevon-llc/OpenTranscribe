#!/usr/bin/env bash
# The deployment footprint in opentr.sh: export the row, add the home overlay to the chain, and
# the `footprint` command (plan 05, FP-4). The reader is scripts/lib/footprint.sh; the command
# body is shared with opentranscribe.sh in scripts/lib/doctor.sh.
# Sourced by opentr.sh, never run on its own.

# Export the active footprint's row and put its overlay on COMPOSE_FILE, the chain every bare
# `docker compose` call of opentr.sh reads (status, logs, shell, restart-*), so those address the
# chain `start` built. OT_FOOTPRINT comes from .env (opentr_load_env) or the shell; empty means
# standard, which changes nothing (C11). An unknown name exits 2.
opentr_footprint_apply() {
    local name="${OT_FOOTPRINT:-}" args
    [ -n "$name" ] || return 0
    footprint_export "$name" .env || exit 2
    args="$(footprint_overlay_args "$name")" || exit 2
    [ -n "$args" ] || return 0
    case ":${COMPOSE_FILE:-}:" in
        *":$FOOTPRINT_HOME_OVERLAY:"*) ;;
        *) export COMPOSE_FILE="${COMPOSE_FILE:+$COMPOSE_FILE:}$FOOTPRINT_HOME_OVERLAY" ;;
    esac
}

# Append the footprint's overlay to $COMPOSE_FILES after every other overlay and before the
# --fresh renames, or return 2 with the reason when the chain cannot run with its layout.
opentr_footprint_chain() {
    local name="${OT_FOOTPRINT:-}" args word
    local files=()
    [ -n "$name" ] || return 0
    for word in $COMPOSE_FILES; do
        [ "$word" = "-f" ] || files+=("$word")
    done
    footprint_refuse "$name" "${files[@]}" || return 2
    args="$(footprint_overlay_args "$name")" || return 2
    [ -n "$args" ] || return 0
    COMPOSE_FILES="$COMPOSE_FILES $args"
    echo "🏠 Footprint $name: home layout ($FOOTPRINT_HOME_OVERLAY)"
}

# ./opentr.sh footprint [set <name>]: restarts through restart_all, the dev stack's own path.
opentr_cmd_footprint() {
    shift
    footprint_command "./opentr.sh" restart_all "$@"
}
