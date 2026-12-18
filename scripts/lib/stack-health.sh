#!/bin/bash
# Stack health helpers: the one-shot migrate run, the post-start health wait and the finished one-shot tidy-up.
# Sourced by scripts/lib/common.sh, which holds the helpers these call (read_env_value and the
# rest). A shipped file: a release-manifest.txt row and an offline-package copy.

[[ -n "${_OT_STACK_HEALTH_SH_LOADED:-}" ]] && return 0
_OT_STACK_HEALTH_SH_LOADED=1

# Run the one-shot `migrate` service when the chain defines it (docs/design/migrate_job_plan.md).
# For paths that skip depends_on (`up --no-deps`, `compose run --no-deps`): the prod API does not
# migrate itself. No-op on pre-0.7.0 compose files, whose API still migrates on startup.
# $1 = "-f a.yml -f b.yml"; returns the step's exit code (1 failed, 3 lock wait, 4 no database).
compose_run_migrate() {
    # Captured, not piped into `grep -q`: under the caller's pipefail, grep exiting on the
    # first match can SIGPIPE `compose config` (141) and read a match as "no migrate service",
    # silently skipping the migration.
    local services
    # shellcheck disable=SC2086 # the compose-files chain is a pre-split `-f a.yml -f b.yml` word list that must split here
    services=$(docker compose $1 config --services 2>/dev/null) || return 0
    grep -qx migrate <<<"$services" || return 0
    echo "🗄️  Running database migrations (one-shot migrate step)..."
    # shellcheck disable=SC2086 # the compose-files chain is a pre-split `-f a.yml -f b.yml` word list that must split here
    docker compose $1 run --rm --no-deps migrate && return 0
    local rc=$?
    echo "❌ The migrate step failed (exit ${rc}: 1 migration failed, 3 migration lock wait timed out, 4 database unreachable)."
    return "$rc"
}

# `docker compose up -d --wait` has a known race (moby/compose): a container
# stuck in a restart loop can be observed "Running" at the instant --wait
# polls, satisfying the wait condition and returning exit 0 even though the
# container never actually came up. Observed live (issue #962): `up --wait`
# reported success while `otfresh-*-postgres` sat in `Restarting (1)`, having
# never initialized, and on a separate run while the frontend container was
# crash-looping on EMFILE. Both times the caller (a human, or an automation
# wrapper like run-dev-tests.sh/test-matrix.sh) had no signal that the stack
# it just "started" was unusable.
#
# Lives here, not in opentr.sh, beside the one-shot tidy-up that runs once it passes.
#
# This is a SECOND, independent check: after `up` returns — regardless of ITS
# exit code — re-inspect what actually exists on disk.
#
# "Core service" = a container of a service in this exact invocation's resolved
# overlay chain (`docker compose $COMPOSE_FILES config --services`, active
# profiles applied), listed with `ps -a -q <those services>`. Nothing outside that
# chain is ever inspected, so an unrelated container sharing this Docker host (e.g.
# GPU 0's tritonserver) is never touched or even looked at. A bare `ps -a` also
# lists the project's ORPHANS: an overlay an earlier run started and stopped
# (`run-dev-tests.sh` leaves `otfresh-<name>-mock-asr` Exited 137) failed the next
# start that never asked for it (wave Dec-13). The service list, not
# `ps --orphans=false`: that flag is newer than some supported Compose v2
# releases, and an unknown flag would empty the list and pass vacuously. When
# `config` fails, every container of the project is inspected (fail closed).
#
# A service still reporting `health: starting` is NOT a failure: Docker's own
# healthcheck state machine already refuses to flip a container to
# "unhealthy" before ITS OWN declared `start_period` elapses (the backend's
# 600s, Keycloak's 120s, ...) — duplicating that budget with a second, global
# timeout here is exactly the mistake that once marked a healthy Keycloak
# unhealthy at 3.5 minutes and aborted a full gate run before a single test
# ran. This function only ever fails on a status Docker itself has already
# decided is bad: `restarting`, `exited`, `dead`, or `unhealthy`. A service
# with no healthcheck at all is judged on container status alone, per the
# same reasoning. Exception: a one-shot (restart policy "no") that exited 0 is done —
# the `migrate` service's success state. A one-shot that exited non-zero still fails.
verify_stack_health() {
    local compose_files="$1"
    local -a broken=()
    local cid name status health exit_code restart_policy chain_services

    # shellcheck disable=SC2086 # the compose-files chain is a pre-split `-f a.yml -f b.yml` word list that must split here
    chain_services="$(docker compose $compose_files config --services 2>/dev/null)" || chain_services=""
    # shellcheck disable=SC2086 # the compose-files chain is a pre-split `-f a.yml -f b.yml` word list that must split here
    for cid in $(docker compose $compose_files ps -a -q $chain_services 2>/dev/null); do
        [ -n "$cid" ] || continue
        name="$(docker inspect --format '{{.Name}}' "$cid" 2>/dev/null | sed 's#^/##')"
        [ -n "$name" ] || name="$cid"
        status="$(docker inspect --format '{{.State.Status}}' "$cid" 2>/dev/null)"
        health="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{end}}' "$cid" 2>/dev/null)"

        exit_code="$(docker inspect --format '{{.State.ExitCode}}' "$cid" 2>/dev/null)"
        restart_policy="$(docker inspect --format '{{.HostConfig.RestartPolicy.Name}}' "$cid" 2>/dev/null)"
        [ "$status:$exit_code:${restart_policy:-no}" = "exited:0:no" ] && continue

        case "$status" in
            restarting | exited | dead)
                echo "❌ ${name}: container state is '${status}', not running."
                broken+=("$name")
                continue
                ;;
        esac
        if [ "$health" = "unhealthy" ]; then
            echo "❌ ${name}: reports unhealthy."
            broken+=("$name")
        fi
    done

    [ ${#broken[@]} -eq 0 ] && return 0

    echo ""
    echo "❌ ./opentr.sh start: 'docker compose up --wait' reported success, but"
    echo "   ${#broken[@]} core service(s) are not actually up: ${broken[*]}"
    echo "   (known --wait race — a crash-looping container can be observed"
    echo "   'Running' at poll time; see issue #962)"
    echo ""
    for name in "${broken[@]}"; do
        echo "📋 Last 30 log lines — ${name}:"
        docker logs --tail=30 "$name" 2>&1 | sed 's/^/     /'
        echo ""
    done
    return 1
}

# The one-shot setup services of a compose chain: every service whose RESOLVED config sets
# `restart: "no"` (today `migrate` and `minio-init`). Derived, not hard-coded, so a new one-shot is
# covered without editing this file. An unset restart key is omitted from `compose config`'s output,
# so a long-running overlay service that merely forgets `restart:` is never listed.
# $1 = "-f a.yml -f b.yml". Prints one service per line; prints nothing when config fails.
ot_oneshot_services() {
    local -a oneshot_chain
    read -r -a oneshot_chain <<<"$1"
    local config
    config=$(docker compose "${oneshot_chain[@]}" config 2>/dev/null) || return 0
    # Captured first, then parsed: piping `compose config` into an early-exiting reader under the
    # caller's pipefail can SIGPIPE it (see compose_run_migrate).
    awk '
    /^[^[:space:]#]/ { in_services = ($0 ~ /^services:/); next }
    in_services && /^  [^[:space:]#][^:]*:[[:space:]]*$/ { svc = $1; sub(/:$/, "", svc); next }
    in_services && /^    restart:[[:space:]]*["'"'"']?no["'"'"']?[[:space:]]*$/ { print svc }
  ' <<<"$config"
}

# Remove the finished one-shot containers of a HEALTHY stack (call it only after the caller's own
# health wait succeeded). Compose has no TTL for a finished `up` service, so `migrate` and
# `minio-init` otherwise stay listed as "Exited (0)" forever. Removing them is safe: the next `up`
# (including `up -d <one service>`, which starts its dependencies) recreates and re-runs both, and
# `docker compose rm` without `--stop` only ever removes stopped containers.
#
# For each one-shot service of the chain:
#   exited 0          -> append its logs to <log_dir>/<service>.log under a timestamped header,
#                        then `docker compose rm -f` it. A log that cannot be saved keeps the container.
#   exited non-zero   -> kept and reported: its logs are the diagnosis.
#   anything else     -> kept and reported (still running, created, restarting).
#   no container      -> skipped (a profile left it out of this start).
# OT_KEEP_ONESHOT_CONTAINERS=true (environment or .env) keeps them all. Never fails the caller.
# $1 = "-f a.yml -f b.yml", $2 = log directory (default: logs).
ot_remove_finished_oneshots() {
    local -a oneshot_chain
    read -r -a oneshot_chain <<<"$1"
    local log_dir="${2:-logs}"
    local keep="${OT_KEEP_ONESHOT_CONTAINERS:-}"
    if [[ -z "$keep" ]] && declare -F read_env_value >/dev/null; then
        keep=$(read_env_value OT_KEEP_ONESHOT_CONTAINERS)
    fi
    case "$keep" in
        true | TRUE | True | 1 | yes)
            echo "ℹ️  Keeping finished one-shot containers (OT_KEEP_ONESHOT_CONTAINERS=${keep})."
            return 0
            ;;
    esac

    local services svc state status code name log_file
    services=$(ot_oneshot_services "$1")
    while IFS= read -r svc; do
        [[ -n "$svc" ]] || continue
        state=$(docker compose "${oneshot_chain[@]}" ps -a --format '{{.State}}|{{.ExitCode}}|{{.Name}}' "$svc" 2>/dev/null || true)
        [[ -n "$state" ]] || continue
        if [[ "$state" == *$'\n'* ]]; then
            echo "ℹ️  Kept one-shot '${svc}': it has more than one container."
            continue
        fi
        status=${state%%|*}
        code=${state#*|}
        code=${code%%|*}
        name=${state##*|}
        if [[ "$status" != exited ]]; then
            echo "ℹ️  Kept one-shot '${svc}': it is still ${status}."
            continue
        fi
        if [[ "$code" != 0 ]]; then
            echo "⚠️  Kept one-shot '${svc}': it exited ${code}. Its logs are the diagnosis (logs ${svc})."
            continue
        fi
        log_file="${log_dir}/${svc}.log"
        if ! { mkdir -p "$log_dir" &&
            printf '===== %s | %s | container %s | exit 0 | saved before removal =====\n' \
                "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$svc" "$name" >>"$log_file" &&
            docker compose "${oneshot_chain[@]}" logs --no-color --timestamps "$svc" >>"$log_file" 2>&1 &&
            echo >>"$log_file"; }; then
            echo "⚠️  Kept one-shot '${svc}': could not save its log to ${log_file}."
            continue
        fi
        if docker compose "${oneshot_chain[@]}" rm -f "$svc" >/dev/null 2>&1; then
            echo "🧹 Removed finished one-shot '${svc}' (exit 0); its log is in ${log_file}"
        else
            echo "⚠️  Could not remove one-shot '${svc}'; its log is in ${log_file}"
        fi
    done <<<"$services"
    return 0
}
