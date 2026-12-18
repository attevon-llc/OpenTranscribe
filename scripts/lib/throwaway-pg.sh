#!/bin/bash
# Throwaway Postgres for tests: start, migrate, export env, clean up. ONE engine, used by
# `scripts/test/run-backend-tests.sh --throwaway-db`. Source it; it defines functions only.
#
#   tpg_provision <python> <backend_dir>   start + wait + export env + the startup migration
#                                          returns 0 · 3 precondition (docker, port, readiness)
#                                          · 4 migration failed
#   tpg_cleanup                            idempotent teardown; safe from EXIT/INT/TERM traps
#
# Safety properties (each pinned by backend/tests/unit/tooling/test_run_backend_tests_throwaway_db.py):
#   * a kernel-assigned free loopback port, never one of the stock-stack ports 5173-5180
#   * a random per-run container name and password, tmpfs data
#   * a private compose project `opentranscribe-pytest-<hex32>`: no project-scoped command
#     against the live stack can match it, and it is the namespace shape
#     scripts/lib/test_artifact_sweep.py (`./opentr.sh test-cleanup`) recognises as a test
#     leftover. A compose-project label of any OTHER shape makes the sweep refuse the container.
#   * every docker call names the ONE container this lib started. Nothing lists, filters, prunes
#     or signals any other container: the host docker daemon is shared (cvat_*, tritonserver)
#     and a name-pattern cleanup has destroyed an unrelated one before.

_TPG_LIB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=stock-port-owners.sh
source "$_TPG_LIB_DIR/stock-port-owners.sh"

TPG_IMAGE="${OT_TEST_PG_IMAGE:-postgres:17.12-alpine}"
TPG_LABEL="ot-test-artifact=1"
TPG_PURPOSE_LABEL="org.opentranscribe.purpose=throwaway-test-db"
TPG_TMPFS_SIZE="${OT_TEST_PG_TMPFS_SIZE:-2g}"
# Postgres's default (100) is exhausted by `-n auto` on a 48-core host: every xdist worker keeps two
# connections (tests/conftest.py's engine and the app's) for the whole session, 96 in all, so any
# test that briefly opens a third on each of a few workers fails unrelated tests with "too many
# clients already". docker-compose.yml sizes the live database the same way (PG_MAX_CONNECTIONS).
TPG_MAX_CONNECTIONS="${OT_TEST_PG_MAX_CONNECTIONS:-300}"
# Server settings for a database the tests own and discard (never the dev stack's, never a --fresh
# stack someone browses): trade crash-safety for speed. postgresql.org/docs/17/non-durability.html:
# fsync=off and full_page_writes=off skip flushes and full-page images that only matter after a crash;
# runtime-config-wal.html: wal_level=minimal needs max_wal_senders=0 and logs the least;
# runtime-config-connection.html: scram_iterations=1 makes each of the many short connections' SCRAM
# login cheap (default 4096); maintenance_work_mem speeds the index builds and VACUUM ANALYZE of
# migrations and seeds. synchronous_commit stays on: a VACUUM after a load must see it committed.
TPG_SERVER_SETTINGS=(
    -c fsync=off
    -c full_page_writes=off
    -c wal_level=minimal
    -c max_wal_senders=0
    -c scram_iterations=1
    -c maintenance_work_mem=512MB
    # The planner's settings are production's, not Postgres's stock ones: docker-compose.yml starts
    # the database with these, and a plan test asserts the plan the app gets. Stock
    # random_page_cost=4 and work_mem=4MB price index probes and hashes differently, so a plan test
    # judged a plan production never runs (2026-12-13: a hash join over every media_file row where
    # production probes the primary key). Kept equal to the compose command by
    # tests/unit/tooling/test_run_backend_tests_throwaway_db.py.
    -c random_page_cost=1.1
    -c effective_cache_size=1GB
    -c work_mem=16MB
    -c effective_io_concurrency=200
    -c default_statistics_target=100
)
TPG_READY_TIMEOUT="${OT_TEST_PG_READY_TIMEOUT:-120}"
# Bound on retries after losing the probe-then-bind race to a concurrent run.
TPG_RUN_ATTEMPTS=5
# A container older than this whose creating run is gone is a leftover of a SIGKILLed runner
# (the EXIT trap cannot run then) and is reaped by the next run. See tpg_reap_stale.
TPG_STALE_AFTER_SECONDS="${OT_TEST_PG_STALE_AFTER_SECONDS:-21600}"
TPG_OWNER_PID_LABEL="org.opentranscribe.owner-pid"
TPG_OWNER_START_LABEL="org.opentranscribe.owner-start"
TPG_CREATED_LABEL="org.opentranscribe.created-epoch"
TPG_USER="postgres"
TPG_DB="transcribe_test"

TPG_NAME="" # set only once `docker run` succeeded: the container this run owns
TPG_PORT=""
TPG_PASSWORD=""
TPG_WORK_DIR=""
TPG_KEEP=0 # 1 = leave the container and temp dir, print how to remove them

# tpg_free_port -> a currently-unbound loopback port (kernel-assigned, so never hard-coded)
tpg_free_port() {
    python3 -c 'import socket
s = socket.socket()
s.bind(("127.0.0.1", 0))
print(s.getsockname()[1])
s.close()'
}

# tpg_port_is_stock <port> -> 0 when it lies in the stock-stack range (stock-port-owners.sh)
tpg_port_is_stock() {
    local port="$1"
    ((port >= STOCK_PORT_LOW && port <= STOCK_PORT_HIGH))
}

# The library world (backend/tests/plan_worlds.py LIBRARY_SEED) does not fit the 2 GB default.
# Measured 2026-12-13 on a run of the auth and admin plan modules: the seed template is 392 MB, every
# module copies it (then with STRATEGY WAL_LOG, so the copy was also written to pg_wal, which
# reached 1.0 GB; a template that large is now copied with FILE_COPY, which writes no such WAL), and the data directory held 2.2 GB with one template and three copies. So: the
# default, plus 512 MB (392 MB rounded up for the rows a test writes) for the template, the copy a
# build renames into it, and one copy per xdist worker, each of which holds its module's copy at once.
TPG_LIBRARY_COPY_MB=512
TPG_BASE_TMPFS_MB=2048

# tpg_pytest_workers <pytest args...> -> the xdist worker count those args run with. `-n auto` (or
# `logical`, or no -n at all: pyproject's addopts carry `-n auto`) is every CPU this process may use.
tpg_pytest_workers() {
    local n="auto" prev=""
    for arg in "$@"; do
        case "$prev" in -n | --numprocesses) n="$arg" ;; esac
        case "$arg" in
            -n?*) n="${arg#-n}" ;;
            --numprocesses=*) n="${arg#--numprocesses=}" ;;
        esac
        prev="$arg"
    done
    case "$n" in
        auto | logical) nproc ;;
        0) echo 1 ;;
        *[!0-9]* | "") nproc ;;
        *) echo "$n" ;;
    esac
}

# tpg_selects_library_world <backend_dir> <pytest args...> -> 0 when a test file those args select
# declares `PLAN_SEED = ... LIBRARY_SEED`. The selection is every argument that names an existing
# path under <backend_dir> (a node id's `::` part dropped); none at all means the default, tests/.
tpg_selects_library_world() {
    local backend_dir="$1" arg path paths=()
    shift
    for arg in "$@"; do
        [[ "$arg" == -* ]] && continue
        path="${arg%%::*}"
        [[ -e "$backend_dir/$path" ]] && paths+=("$backend_dir/$path")
    done
    ((${#paths[@]})) || paths=("$backend_dir/tests")
    grep -rqE --include='*.py' '^PLAN_SEED[[:space:]]*=.*LIBRARY_SEED' "${paths[@]}" 2>/dev/null
}

# tpg_size_tmpfs <backend_dir> <pytest args...> -> sets TPG_TMPFS_SIZE for what the run selects,
# unless OT_TEST_PG_TMPFS_SIZE was given (an explicit size always wins). tmpfs is a ceiling, not a
# reservation: only what Postgres writes takes memory.
tpg_size_tmpfs() {
    local backend_dir="$1" workers
    shift
    [[ -n "${OT_TEST_PG_TMPFS_SIZE:-}" ]] && return 0
    tpg_selects_library_world "$backend_dir" "$@" || return 0
    workers="$(tpg_pytest_workers "$@")"
    TPG_TMPFS_SIZE="$((TPG_BASE_TMPFS_MB + (workers + 2) * TPG_LIBRARY_COPY_MB))m"
    echo ">> library world selected, ${workers} xdist worker(s): tmpfs ${TPG_TMPFS_SIZE}" >&2
}

# tpg_proc_start <pid> -> the kernel start time (clock ticks) of <pid>, empty when it is gone.
# Paired with the pid so a recycled pid is not mistaken for the original runner.
tpg_proc_start() {
    local stat
    stat="$(cat "/proc/$1/stat" 2>/dev/null)" || return 0
    stat="${stat##*) }" # comm may hold spaces; field 22 is the 20th after the closing paren
    set -- $stat
    echo "${20:-}"
}

# tpg_reap_stale -> remove containers of EXACTLY this lib's shape (name ot-testdb-<12hex> AND
# compose project opentranscribe-pytest-<32hex> AND both test labels) that are older than
# TPG_STALE_AFTER_SECONDS and whose recorded creator (pid + start time) no longer exists.
# Every removal names one container selected by that full shape; anything else is skipped.
tpg_reap_stale() {
    local now name pid start created project cstr
    now="$(date +%s)"
    while IFS='|' read -r name pid start created project; do
        [[ "$name" =~ ^ot-testdb-[0-9a-f]{12}$ ]] || continue
        [[ "$project" =~ ^opentranscribe-pytest-[0-9a-f]{32}$ ]] || continue
        if [[ ! "$created" =~ ^[0-9]+$ ]]; then
            # Containers from before the labels existed: fall back to docker's own timestamp.
            cstr="$(docker inspect -f '{{.Created}}' "$name" 2>/dev/null)" || continue
            created="$(date -d "$cstr" +%s 2>/dev/null)" || continue
        fi
        ((now - created >= TPG_STALE_AFTER_SECONDS)) || continue
        if [[ "$pid" =~ ^[0-9]+$ && -n "$start" && "$(tpg_proc_start "$pid")" == "$start" ]]; then
            continue # its runner is still alive
        fi
        echo "reaping stale throwaway postgres ${name} (creator gone)" >&2
        docker rm -f "$name" >/dev/null 2>&1 || true
    done < <(docker container ls -a --filter "label=${TPG_LABEL}" --filter "label=${TPG_PURPOSE_LABEL}" \
        --format "{{.Names}}|{{.Label \"${TPG_OWNER_PID_LABEL}\"}}|{{.Label \"${TPG_OWNER_START_LABEL}\"}}|{{.Label \"${TPG_CREATED_LABEL}\"}}|{{.Label \"com.docker.compose.project\"}}" 2>/dev/null)
    return 0
}

# tpg_start -> sets TPG_NAME/TPG_PORT/TPG_PASSWORD; returns 1 with a message on failure.
tpg_start() {
    local attempt out candidate project platform platform_args=()
    candidate="ot-testdb-$(head -c 6 /dev/urandom | od -An -tx1 | tr -d ' \n')"
    project="opentranscribe-pytest-$(head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \n')"
    TPG_PASSWORD="pw$(head -c 8 /dev/urandom | od -An -tx1 | tr -d ' \n')"
    # Anchored: a prefix match must neither refuse nor select anybody else's container.
    if [[ -n "$(docker ps -a --filter "name=^${candidate}\$" --format '{{.Names}}')" ]]; then
        echo "container ${candidate} already exists; refusing to touch it" >&2
        return 1
    fi
    tpg_reap_stale
    # Pin the image platform to the daemon's own: a foreign-arch image left in the local store
    # by a multi-arch build would otherwise be picked.
    if platform="$(docker version --format '{{.Server.Os}}/{{.Server.Arch}}' 2>/dev/null)" &&
        [[ -n "$platform" && "$platform" != "/" ]]; then
        platform_args=(--platform "$platform")
    fi
    for attempt in $(seq 1 "$TPG_RUN_ATTEMPTS"); do
        TPG_PORT="$(tpg_free_port)" || {
            echo "cannot pick a free port" >&2; return 1
        }
        if tpg_port_is_stock "$TPG_PORT"; then
            echo "refusing stock port ${TPG_PORT} (${STOCK_PORT_LOW}-${STOCK_PORT_HIGH} belongs to the dev stack)" >&2
            return 1
        fi
        if out="$(docker run -d --rm --name "$candidate" ${platform_args[@]+"${platform_args[@]}"} \
            --label "$TPG_LABEL" --label "$TPG_PURPOSE_LABEL" \
            --label "com.docker.compose.project=${project}" \
            --label "${TPG_OWNER_PID_LABEL}=$$" \
            --label "${TPG_OWNER_START_LABEL}=$(tpg_proc_start "$$")" \
            --label "${TPG_CREATED_LABEL}=$(date +%s)" \
            -e POSTGRES_USER="$TPG_USER" -e POSTGRES_PASSWORD="$TPG_PASSWORD" -e POSTGRES_DB="$TPG_DB" \
            -p "127.0.0.1:${TPG_PORT}:5432" \
            --tmpfs "/var/lib/postgresql/data:rw,size=${TPG_TMPFS_SIZE}" \
            "$TPG_IMAGE" postgres -c "max_connections=${TPG_MAX_CONNECTIONS}" \
            "${TPG_SERVER_SETTINGS[@]}" 2>&1)"; then
            TPG_NAME="$candidate"
            return 0
        fi
        # A name conflict means the container is somebody else's: never remove it.
        [[ "$out" == *"already in use by container"* ]] && {
            echo "$out" >&2; return 1
        }
        # The failed create may have left our own container behind.
        docker rm -f "$candidate" >/dev/null 2>&1 || true
        if [[ "$out" == *"port is already allocated"* || "$out" == *"address already in use"* ]] &&
            ((attempt < TPG_RUN_ATTEMPTS)); then
            echo "port ${TPG_PORT} was taken by a concurrent run; retrying on another port" >&2
            continue
        fi
        echo "$out" >&2
        return 1
    done
    return 1
}

# tpg_wait_ready -> 0 once two consecutive TCP queries succeed (the image restarts postgres once
# during init and the init-time server listens on the unix socket only, so one success, or a
# socket probe, is not proof), 1 after TPG_READY_TIMEOUT seconds.
tpg_wait_ready() {
    local deadline=$((SECONDS + TPG_READY_TIMEOUT)) ok=0
    while ((SECONDS < deadline)); do
        if docker exec "$TPG_NAME" psql -h 127.0.0.1 -U "$TPG_USER" -d "$TPG_DB" -tAc 'SELECT 1' >/dev/null 2>&1; then
            ok=$((ok + 1))
            ((ok >= 2)) && return 0
        else
            ok=0
        fi
        sleep 0.5
    done
    echo "postgres in ${TPG_NAME} not ready after ${TPG_READY_TIMEOUT}s" >&2
    docker logs --tail 20 "$TPG_NAME" >&2 2>&1 || true
    return 1
}

# tpg_keep -> leave the container and temp dir in place on exit (tpg_cleanup prints how to remove)
tpg_keep() { TPG_KEEP=1; }

# tpg_export_env -> point the app and alembic at the throwaway database.
# POSTGRES_HOST is explicit because alembic does not import conftest (which forces localhost)
# and would resolve the compose service name; DATA/MODELS/TEMP_DIR because config.py defaults
# them to /app/... and mkdirs them; SKIP_S3/SKIP_OPENSEARCH because conftest would otherwise
# enable S3-backed tests if anything at all answers on :5178/:5180.
tpg_export_env() {
    TPG_WORK_DIR="$(mktemp -d -t ot-throwaway-db.XXXXXX)" || return 1
    mkdir -p "$TPG_WORK_DIR"/{data,models,temp}
    export DATA_DIR="$TPG_WORK_DIR/data" MODELS_DIR="$TPG_WORK_DIR/models" TEMP_DIR="$TPG_WORK_DIR/temp"
    export POSTGRES_HOST=127.0.0.1 POSTGRES_PORT="$TPG_PORT" POSTGRES_USER="$TPG_USER" \
        POSTGRES_PASSWORD="$TPG_PASSWORD" POSTGRES_DB="$TPG_DB"
    export SKIP_S3=True SKIP_OPENSEARCH=True TESTING=True
    # The proof `scale_dataset --throwaway-db` checks against the settings it connects with.
    export OT_THROWAWAY_PG="127.0.0.1:${TPG_PORT}/${TPG_DB}"
    # Settings derives both URLs from POSTGRES_*. An exported URL would leak into every Settings()
    # a unit test builds, and an ambient one (or a role split) would point this run elsewhere.
    unset DATABASE_URL MIGRATION_DATABASE_URL POSTGRES_APP_USER POSTGRES_APP_PASSWORD POSTGRES_SSLMODE
}

# tpg_provision <python> <backend_dir>
# The migration runs from <backend_dir>, i.e. THIS checkout's alembic, so the schema matches the
# branch under test rather than whatever the dev stack happens to run. It is the backend's own
# startup step (app.db.migrations.run_migrations), not a bare `alembic upgrade head`: several
# indexes the models declare (uq_user_lower_email, the trigram and keyset indexes) have no
# revision and are built only by that step after the upgrade, so a bare upgrade leaves the
# database short of what every deployment runs.
tpg_provision() {
    local py="$1" backend_dir="$2"
    command -v docker >/dev/null 2>&1 || {
        echo "error: docker not found on PATH" >&2; return 3
    }
    command -v python3 >/dev/null 2>&1 || {
        echo "error: python3 not found on PATH" >&2; return 3
    }
    tpg_start || return 3
    tpg_wait_ready || return 3
    tpg_export_env || {
        echo "error: cannot create a temp dir" >&2; return 3
    }
    echo ">> ${TPG_NAME} on 127.0.0.1:${TPG_PORT}; startup migration from ${backend_dir}" >&2
    (cd "$backend_dir" && "$py" -c 'from app.db.migrations import run_migrations; run_migrations()' >&2) ||
        {
            echo "error: the startup migration (alembic upgrade head + post-upgrade indexes) failed" >&2; return 4
        }
}

# tpg_cleanup -> teardown for EXIT/INT/TERM traps. Idempotent: INT/TERM handlers `exit`, which
# fires the EXIT trap a second time, and the second pass must find nothing left to do.
tpg_cleanup() {
    local name="$TPG_NAME" work="$TPG_WORK_DIR"
    TPG_NAME=""
    TPG_WORK_DIR=""
    if ((TPG_KEEP)); then
        if [[ -n "$name" || -n "$work" ]]; then
            echo "--keep: left container '${name}' and ${work}. Remove with:" >&2
            echo "  docker rm -f ${name}; rm -rf ${work}" >&2
        fi
        return 0
    fi
    if [[ -n "$name" ]]; then
        docker rm -f "$name" >/dev/null 2>&1 || true
    fi
    if [[ -n "$work" ]]; then
        rm -rf -- "$work"
    fi
    return 0
}
