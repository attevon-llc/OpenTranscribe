#!/bin/bash
# Read a scenario's media_file rows from its postgres_data volume while its stack is gone.
#
# B-legacy's 0.6.x `update-full` takes every container down before it fails, so after it there is
# no postgres container to `docker exec` into and the "rows survive" check read nothing. The rows are
# read instead by a throwaway server of the image that last opened the volume (the FROM release's,
# recorded while it ran): no network, the release-test and project labels (so every teardown path
# reaps a leftover), read-only transactions, a bounded wait that covers crash recovery on a slow disk
# (over 100 s measured on this host), and a stop that waits for the shutdown checkpoint.
#
# Each function returns 1 with the reason for odr_error, never exits. The rows land in ODR_ROWS, read
# with odr_rows (a global, so a caller keeps both the rows and the reason without a subshell).
# Sourced by upgrade-variants.sh. Needs TEST_LABEL and RB_MEDIA_ROWS_SQL (update-commands.sh).

ODR_ERR=""
ODR_ROWS=""
#: Seconds the throwaway server may take to accept connections (crash recovery included).
ODR_READY_TIMEOUT_S="${ODR_READY_TIMEOUT_S:-600}"
#: Seconds `docker stop` waits for postgres's shutdown checkpoint (the compose file's grace).
ODR_STOP_GRACE_S="${ODR_STOP_GRACE_S:-120}"

odr_error() { printf '%s' "$ODR_ERR"; }
# odr_rows -> the rows the last successful odr_media_rows read.
odr_rows() { printf '%s' "$ODR_ROWS"; }

# odr_postgres_volume PROJECT -> the project's postgres_data volume.
odr_postgres_volume() {
    docker volume ls -q --filter "label=com.docker.compose.project=$1" \
        --filter "label=com.docker.compose.volume=postgres_data" 2>/dev/null | head -n 1
}

# odr_wait_ready NAME -- 0 once NAME accepts connections, 1 (ODR_ERR) when it exits or times out.
odr_wait_ready() {
    local name="$1" deadline=$((SECONDS + ODR_READY_TIMEOUT_S)) state
    until docker exec "$name" pg_isready -q -U postgres >/dev/null 2>&1; do
        state="$(docker inspect --format '{{.State.Status}}' "$name" 2>/dev/null)" || state=""
        if [[ "$state" != running ]]; then
            ODR_ERR="the throwaway postgres ${name} stopped (${state:-gone}): $(docker logs --tail 5 "$name" 2>&1 | tr '\n' ' ')"
            return 1
        fi
        if ((SECONDS >= deadline)); then
            ODR_ERR="the throwaway postgres ${name} did not accept connections within ${ODR_READY_TIMEOUT_S}s"
            return 1
        fi
        sleep 2
    done
}

# odr_media_rows PROJECT IMAGE -- ODR_ROWS = the media_file rows of PROJECT's postgres_data volume,
#   read by a throwaway IMAGE server. Refuses while any container still mounts the volume.
odr_media_rows() {
    local project="$1" image="$2" name="$1-rowread" vol users rc=0
    ODR_ERR="" ODR_ROWS=""
    if [[ -z "$image" ]]; then
        ODR_ERR="no postgres image was recorded before the run"
        return 1
    fi
    vol="$(odr_postgres_volume "$project")"
    if [[ -z "$vol" ]]; then
        ODR_ERR="project ${project} has no postgres_data volume"
        return 1
    fi
    users="$(docker ps -aq --filter "volume=$vol" 2>/dev/null)" || users=""
    if [[ -n "$users" ]]; then
        ODR_ERR="volume ${vol} is still mounted by $(tr '\n' ' ' <<<"$users")"
        return 1
    fi
    if ! docker run -d --name "$name" --network none --label "$TEST_LABEL" \
        --label "com.docker.compose.project=$project" \
        -v "$vol:/var/lib/postgresql/data" "$image" >/dev/null; then
        ODR_ERR="could not start a throwaway postgres on ${vol}"
        docker rm "$name" >/dev/null 2>&1 || true
        return 1
    fi
    if odr_wait_ready "$name"; then
        ODR_ROWS="$(docker exec -e PGOPTIONS='-c default_transaction_read_only=on' "$name" \
            psql -tA -F'|' -v ON_ERROR_STOP=1 -U postgres opentranscribe -c "$RB_MEDIA_ROWS_SQL")" || {
                ODR_ERR="reading media_file from ${vol} failed"
                rc=1
            }
    else
        rc=1
    fi
    docker stop -t "$ODR_STOP_GRACE_S" "$name" >/dev/null 2>&1 || true
    docker rm "$name" >/dev/null 2>&1 || true
    return "$rc"
}
