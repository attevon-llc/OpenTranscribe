#!/bin/bash
# Copy a scenario's named volumes while its stack is down, and put the copy back (test-upgrade.sh).
#
# Phase 06c copies every named volume of the FROM install; before each B-doc and B-legacy variant
# (phase 17b) upgrade-variants.sh copies them back. A database dump alone is not enough: by then
# the TO release's OpenSearch has opened opensearch_data, and an OpenSearch node cannot open data
# a newer version wrote (docs-site/docs/operations/upgrading-to-0-7-0.md, rolling back to 0.6.x), so
# the FROM release's own `start` on that volume never became healthy (D-050).
#
# Copies run in the pinned probe image (GR_PROBE_IMAGE, lib/guardrails-stock-volumes.sh) and only
# while no container of the project runs: a copy of a running database's files is not consistent.
# A volume is written only when it belongs to the project, carries the release-test label (or the
# project is an ot-reltest-* namespace, ours whole) and has no live-data marker.
#
# Each function returns 1 with the reason for vs_error, never exits, so a caller can record it.
# Sourced by upgrade-variants.sh. Needs gr_volume_has_live_marker, gr_live_marker_reason,
# gr_host_platform and GR_PROBE_IMAGE (guardrails-stock-volumes.sh) and TEST_LABEL.

VS_ERR=""
# vs_error -> why the last vs_* call returned 1.
vs_error() { printf '%s' "$VS_ERR"; }
#: The prefix of a snapshot volume's name. ot-reltest-* is a release-test name every cleanup path
#: accepts (gr_cleanup, gr_teardown_owned_project); the project label keeps it with its scenario.
VS_SNAPSHOT_PREFIX="ot-reltest-preupgrade-"
#: The label that names the volume a snapshot was taken from.
VS_SOURCE_LABEL="com.opentranscribe.preupgrade-of"

# vs_volumes PROJECT -> the project's compose volumes (a snapshot has no compose volume label).
vs_volumes() {
    docker volume ls -q --filter "label=com.docker.compose.project=$1" \
        --filter "label=com.docker.compose.volume" 2>/dev/null | sort
}

# vs_running PROJECT -> the project's running containers.
vs_running() {
    docker ps -q --filter "label=com.docker.compose.project=$1" 2>/dev/null || true
}

# vs_labels VOLUME -> "project|compose volume key|release-test label".
vs_labels() {
    docker volume inspect "$1" --format \
        '{{index .Labels "com.docker.compose.project"}}|{{index .Labels "com.docker.compose.volume"}}|{{index .Labels "com.opentranscribe.release-test"}}' \
        2>/dev/null
}

# vs_guard PROJECT VOLUME -- 0 when the harness may overwrite VOLUME, else 1 with VS_ERR.
vs_guard() {
    local project="$1" vol="$2" labels owner tag rc
    labels="$(vs_labels "$vol")" || labels=""
    owner="${labels%%|*}"
    tag="${labels##*|}"
    [[ "$tag" == "<no value>" ]] && tag=""
    if [[ "$owner" != "$project" ]]; then
        VS_ERR="volume $vol belongs to project '${owner:-none}', not '$project'"
        return 1
    fi
    if [[ "$project" != ot-reltest-* && -z "$tag" ]]; then
        VS_ERR="volume $vol carries no com.opentranscribe.release-test label"
        return 1
    fi
    if gr_volume_has_live_marker "$vol"; then rc=0; else rc=$?; fi
    if ((rc != 1)); then
        VS_ERR="volume $vol: $(gr_live_marker_reason "$rc")"
        return 1
    fi
}

# vs_require_down PROJECT -- 0 when no container of PROJECT runs, else 1 with VS_ERR.
vs_require_down() {
    local running
    running="$(vs_running "$1")"
    [[ -z "$running" ]] && return 0
    VS_ERR="containers of project $1 are still running ($(tr '\n' ' ' <<<"$running")); a copy of live data is not consistent"
    return 1
}

# vs_copy SRC DST -- replace DST's content with SRC's, owner and mode of the root included (a
#   Postgres data directory must stay 0700 and owned by its user). SRC "-" empties DST.
vs_copy() {
    local src="$1" dst="$2" platform script platform_args=()
    if platform="$(gr_host_platform 2>/dev/null)"; then
        platform_args=(--platform "$platform")
    fi
    if [[ "$src" == "-" ]]; then
        docker run --rm "${platform_args[@]}" -v "$dst:/to" "$GR_PROBE_IMAGE" \
            sh -c 'find /to -mindepth 1 -delete' >/dev/null
        return
    fi
    script='find /to -mindepth 1 -delete && cp -a /from/. /to/ &&
        chown "$(stat -c %u:%g /from)" /to && chmod "$(stat -c %a /from)" /to'
    docker run --rm "${platform_args[@]}" -v "$src:/from:ro" -v "$dst:/to" "$GR_PROBE_IMAGE" \
        sh -c "$script" >/dev/null
}

# vs_snapshot PROJECT RECORD -- copy every compose volume of PROJECT into its own snapshot volume
#   and write `<volume> TAB <snapshot>` lines to RECORD. The stack must be down.
vs_snapshot() {
    local project="$1" record="$2" vol key snap labels lines=""
    VS_ERR=""
    vs_require_down "$project" || return 1
    for vol in $(vs_volumes "$project"); do
        vs_guard "$project" "$vol" || return 1
        labels="$(vs_labels "$vol")" || labels=""
        key="${labels#*|}"
        key="${key%%|*}"
        snap="${VS_SNAPSHOT_PREFIX}${project}_${key}"
        if ! docker volume create --label "com.docker.compose.project=$project" \
            --label "$TEST_LABEL" --label "$VS_SOURCE_LABEL=$vol" "$snap" >/dev/null; then
            VS_ERR="could not create snapshot volume $snap"
            return 1
        fi
        if ! vs_copy "$vol" "$snap"; then
            VS_ERR="copying $vol into $snap failed"
            return 1
        fi
        lines+="${vol}"$'\t'"${snap}"$'\n'
    done
    if [[ -z "$lines" ]]; then
        VS_ERR="project $project has no named volume to copy"
        return 1
    fi
    printf '%s' "$lines" >"$record"
}

# vs_restore PROJECT RECORD -- put every recorded snapshot back into its volume, and empty each
#   compose volume of PROJECT created after the snapshot (a FROM install has none of them; an empty
#   named volume is what a first `up` would make). The stack must be down.
vs_restore() {
    local project="$1" record="$2" vol snap recorded
    VS_ERR=""
    if [[ ! -s "$record" ]]; then
        VS_ERR="no pre-upgrade volume record at $record (phase 06c did not complete)"
        return 1
    fi
    vs_require_down "$project" || return 1
    recorded="$(cut -f1 "$record")"
    while IFS=$'\t' read -r vol snap; do
        [[ -n "$vol" ]] || continue
        if ! docker volume inspect "$vol" >/dev/null 2>&1; then
            VS_ERR="volume $vol of the pre-upgrade copy is gone"
            return 1
        fi
        vs_guard "$project" "$vol" || return 1
        if ! vs_copy "$snap" "$vol"; then
            VS_ERR="copying $snap back into $vol failed"
            return 1
        fi
    done <"$record"
    for vol in $(vs_volumes "$project"); do
        grep -qxF "$vol" <<<"$recorded" && continue
        vs_guard "$project" "$vol" || return 1
        if ! vs_copy - "$vol"; then
            VS_ERR="emptying $vol (created after the pre-upgrade copy) failed"
            return 1
        fi
    done
}
