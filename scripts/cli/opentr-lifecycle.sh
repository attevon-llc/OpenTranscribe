#!/usr/bin/env bash
# opentr.sh restart-*, stop, remove and purge, and the rebuild-backend command.
# Sourced by opentr.sh, never run on its own.

# backup_database / restore_database moved to scripts/lib/common.sh (issue #613),
# parameterized by a leading compose-files chain and front-end name so opentr.sh and
# opentranscribe.sh share exactly one implementation of the DROP DATABASE restore path.
# common.sh is sourced at the top of this file, so both functions are already in scope.

# Function to restart backend services (backend, all celery workers, flower) without database reset
# Resolve which deployment the restart-* commands act on.
#
# The restart-* dispatch arms used to take NO arguments and call bare
# `docker compose restart`, which resolves the DEFAULT compose project. So
# `restart-backend --fresh <name>` did not merely ignore `--fresh` — it silently
# restarted the main dev stack instead, printed "restarted successfully", and then
# printed the default project's (often empty) container table. Two stacks, one of
# them live, and no message distinguishing them.
#
# Sets RESTART_CHAIN / RESTART_PROJECT / RESTART_LABEL for the caller. Same
# COMPOSE_PROJECT_NAME + fresh_compose_chain idiom fresh_stop/fresh_status use.
restart_resolve_target() {
    RESTART_CHAIN=""
    RESTART_PROJECT=""
    RESTART_LABEL="the default deployment"
    while [ $# -gt 0 ]; do
        case "$1" in
            --fresh)
                shift
                if [ $# -eq 0 ] || [ -z "${1:-}" ]; then
                    echo "❌ --fresh needs a deployment name (see: ./opentr.sh fresh-list)" >&2
                    return 2
                fi
                local _name
                _name="$(fresh_sanitize_name "$1")"
                if [ ! -f "${FRESH_OVERLAY_DIR}/${_name}.yml" ]; then
                    # Refuse rather than fall through to the default project — falling
                    # through is what restarted the live stack on a typo'd name.
                    echo "❌ No fresh deployment '${_name}' (no ${FRESH_OVERLAY_DIR}/${_name}.yml)." >&2
                    echo "   Known deployments: ./opentr.sh fresh-list" >&2
                    return 2
                fi
                RESTART_PROJECT="$(fresh_project_name "$_name")"
                RESTART_CHAIN="$(fresh_compose_chain "$_name")"
                RESTART_LABEL="fresh deployment '${_name}' (project ${RESTART_PROJECT})"
                shift
                ;;
            *)
                echo "❌ Unknown option for restart: $1" >&2
                return 2
                ;;
        esac
    done
    return 0
}

# Run `docker compose` against the resolved target. Stderr is NOT discarded and the
# exit status IS returned: the old code sent both to /dev/null, so "✅ restarted
# successfully" printed whether or not anything had been restarted.
restart_compose() {
    if [ -n "$RESTART_PROJECT" ]; then
        local -a chain_args
        read -r -a chain_args <<<"$RESTART_CHAIN"
        COMPOSE_PROJECT_NAME="$RESTART_PROJECT" docker compose "${chain_args[@]}" "$@"
    else
        # No --fresh: bare `docker compose`, which in a repo clone auto-loads
        # deploy/compose/dev/docker-compose.dev.yml. Byte-identical to the previous behaviour, so
        # the default path is unchanged by this fix.
        docker compose "$@"
    fi
}

# Function to restart frontend only
restart_frontend() {
    restart_resolve_target "$@" || return $?
    echo "🔄 Restarting frontend service on ${RESTART_LABEL}..."

    # No -t/drain here (issue #782): the frontend holds no CUDA context, so the default
    # grace period is correct as-is. See backend/tests/unit/tooling/test_teardown_call_sites_drain.py's
    # allowlist entry for this exact line.
    local rc=0
    restart_compose restart frontend || rc=$?
    if [ "$rc" -ne 0 ]; then
        echo "❌ Frontend restart FAILED on ${RESTART_LABEL} (docker compose exit ${rc})." >&2
        return "$rc"
    fi
    echo "✅ Frontend service restarted successfully on ${RESTART_LABEL}."

    # Display container status
    echo "📊 Container status:"
    restart_compose ps
}

# Function to restart all services without resetting the database
restart_all() {
    restart_resolve_target "$@" && engine_relink_for_restart "$RESTART_PROJECT" "" || return $?
    echo "🔄 Restarting all services on ${RESTART_LABEL} without database reset..."

    # Restart all services in place - docker compose handles dependency ordering.
    # -t "$OT_STOP_GRACE_GPU" (issue #782): see restart_backend()'s comment -- `restart`
    # passes only options.Timeout, so pre-recreate containers need it explicit here too.
    local rc=0
    restart_compose restart -t "$OT_STOP_GRACE_GPU" || rc=$?
    if [ "$rc" -ne 0 ]; then
        echo "❌ Restart FAILED on ${RESTART_LABEL} (docker compose exit ${rc})." >&2
        return "$rc"
    fi
    echo "✅ All services restarted successfully on ${RESTART_LABEL}."

    # Display container status
    echo "📊 Container status:"
    restart_compose ps
}

# Helper: stop all containers from both dev and prod compose chains, plus stragglers
# Drain (b): container-driven counterpart to ot_drain_gpu_workers() (scripts/lib/common.sh),
# for stop_all_containers() specifically -- it runs BOTH a dev and a prod compose chain
# below, so no single chain is guaranteed to be the one that actually started a given
# service (e.g. after an overlay changed between the run that created a container and
# this one). Reads the SAME overridable project labels the straggler loop in
# stop_all_containers() uses, for the identical reason (issue #693): a bare name-prefix
# match previously stopped-and-removed an unrelated container ("opentranscribe-homepage",
# a dashboard app from a different compose project sharing the name prefix by
# coincidence) on this host. Matches by NAME SUBSTRING, not prefix, so it also reaches
# gpu-scale's celery-worker-gpu-scaled,
# a --fresh project's otfresh-<name>-celery-worker, and the engine's default
# project-prefixed name (e.g. transcribe-app-ot-engine-1) -- none of which carry the
# bare "opentranscribe-celery-worker" name a literal match would assume. Backgrounded +
# `wait` so N workers drain in PARALLEL, not N times OT_STOP_GRACE_GPU serially.
#
# ⚠️ A LABEL-based selector (e.g. com.opentranscribe.gpu=true) is tempting and WRONG:
# labels are also baked at container CREATE time, so it would miss exactly the
# pre-upgrade containers this helper exists to reach.
ot_drain_gpu_workers_by_container() {
    local pids=()
    local gpu_container
    for gpu_container in $({
        docker ps --filter "label=com.docker.compose.project=${OPENTR_STOP_PROJECT_LABEL:-opentranscribe}" --format '{{.Names}}' 2>/dev/null
        docker ps --filter "label=com.docker.compose.project=${OPENTR_STOP_PROJECT_LABEL_ALT:-$(ot_compose_project)}" --format '{{.Names}}' 2>/dev/null
    } | sort -u); do
        case "$gpu_container" in
            # *diar-native* reaches a sidecar container a pre-v0.8.0 stack left running: it holds
            # a CUDA context too, so it gets the same grace instead of the straggler loop's 10 s.
            *celery-worker* | *celery-cpu-worker* | *celery-redaction* | *ot-engine* | *diar-native*)
                docker stop -t "$OT_STOP_GRACE_GPU" "$gpu_container" 2>/dev/null &
                pids+=("$!")
                ;;
        esac
    done
    local pid
    for pid in "${pids[@]:-}"; do
        [ -n "$pid" ] && wait "$pid" 2>/dev/null
    done
}

# Remove the ANONYMOUS volumes of this chain's stopped containers (WASTE_AUDIT W7).
# `compose down` without -v leaves them behind, so every stop/start leaked one per image
# VOLUME declaration. `compose rm -fsv` (-f no prompt, -s stop first, -v anonymous volumes
# only; Compose CLI reference, `docker compose rm`) removes exactly those. It never takes a
# NAMED volume, and this must never become `down -v` on the plain stop path. Called as
# `ot_rm_anonymous_volumes <subcommand> <compose -f args...>`: only a `down` stop reaches it.
# COMPOSE_PROJECT_NAME is inherited from the caller's environment prefix.
ot_rm_anonymous_volumes() {
    local sub="$1"
    shift
    [ "$sub" = "down" ] || return 0
    COMPOSE_PROFILES="*" docker compose "$@" rm -fsv 2>/dev/null || true
}

stop_all_containers() {
    # Drain CUDA-holding workers before EITHER `down`/stop chain below reaches them
    # (issue #782) -- see ot_drain_gpu_workers_by_container()'s docstring for why this is
    # container-driven rather than chain-driven here specifically.
    ot_drain_gpu_workers_by_container

    # Dev compose chain. COMPOSE_PROFILES="*" closes issue #782's N5 finding: without it, this
    # chain never named the services a profile gates, so celery-worker-gpu-scaled was reachable
    # only by the straggler loop below
    # (same fix shape fresh_destroy() already uses for the identical class of profile leak).
    local dev_chain="-f docker-compose.yml -f deploy/compose/dev/docker-compose.dev.yml \
    -f deploy/compose/docker-compose.gpu.yml \
    -f deploy/compose/docker-compose.gpu-scale.yml \
    -f deploy/compose/docker-compose.nas.yml"
    local -a chain_args
    read -r -a chain_args <<<"$dev_chain"
    ot_rm_anonymous_volumes "$1" "${chain_args[@]}"
    COMPOSE_PROFILES="*" docker compose "${chain_args[@]}" "$@" 2>/dev/null || true

    # Prod compose chain. Same N5 fix as the dev chain above.
    local prod_chain="-f docker-compose.yml -f deploy/compose/docker-compose.prod.yml \
    -f deploy/compose/docker-compose.local.yml -f deploy/compose/docker-compose.gpu.yml \
    -f deploy/compose/docker-compose.gpu-scale.yml \
    -f deploy/compose/docker-compose.nas.yml \
    -f deploy/compose/docker-compose.nginx.yml -f deploy/compose/docker-compose.pki.yml \
    -f deploy/compose/services/docker-compose.pki-certs.yml"
    read -r -a chain_args <<<"$prod_chain"
    ot_rm_anonymous_volumes "$1" "${chain_args[@]}"
    COMPOSE_PROFILES="*" docker compose "${chain_args[@]}" "$@" 2>/dev/null || true

    # Catch stragglers: containers left over from THIS project's compose chains
    # that a `docker compose down` above didn't reach (e.g. an overlay that
    # changed between runs). Filtered by compose PROJECT label, not a bare name
    # prefix -- a prefix match previously stopped-and-removed an unrelated
    # container on this host ("opentranscribe-homepage", a dashboard app from a
    # different compose project sharing the name prefix by coincidence). Two
    # project names are legitimate here: "opentranscribe" (every service with an
    # explicit container_name) and this checkout's own compose project (ot_compose_project;
    # the ot-engine service has no explicit container_name, so compose falls back to the
    # directory basename).
    #
    # The two project names are parameterised ONLY so the test that drives this
    # real loop body (backend/tests/unit/tooling/test_opentr_stop_container_scoping.py)
    # can point it at a throwaway namespace instead of the live stack -- running
    # the loop unmodified against a developer's daemon destroyed 16 running
    # containers (issue #693). Nothing in this script, and nothing shipped, ever
    # sets them: unset, both expand to the literals they replaced, so `opentr.sh
    # stop` behaves exactly as before.
    for container in $({
        docker ps -a --filter "label=com.docker.compose.project=${OPENTR_STOP_PROJECT_LABEL:-opentranscribe}" --format '{{.Names}}' 2>/dev/null
        docker ps -a --filter "label=com.docker.compose.project=${OPENTR_STOP_PROJECT_LABEL_ALT:-$(ot_compose_project)}" --format '{{.Names}}' 2>/dev/null
    } | sort -u); do
        docker stop "$container" 2>/dev/null && docker rm -v "$container" 2>/dev/null || true
    done
}

# Function to remove containers and data volumes (but preserve images)
remove_system() {
    echo "🗑️ Stopping containers and removing data volumes..."
    stop_all_containers down -v

    echo "✅ Containers and data volumes removed. Images preserved for faster rebuilds."
}

# Function to purge everything including images (most destructive)
purge_system() {
    echo "💥 Purging ALL OpenTranscribe resources including images..."
    echo "🗑️ Stopping and removing containers, volumes, and images..."
    stop_all_containers down -v --rmi all

    # Remove any remaining images of THIS project. A bare `reference=*opentranscribe*`
    # glob also matched every --fresh stack's `:otfresh-<name>` tags and unrelated projects'
    # images, so the set is limited to (1) the refs this checkout's compose chains resolve
    # (minus --fresh tags) and (2) images compose labelled with this project's names.
    echo "🗑️ Removing any remaining OpenTranscribe images..."
    local _imgs _chain _p
    local -a chain_args
    _imgs="$({
        for _chain in "-f docker-compose.yml -f deploy/compose/dev/docker-compose.dev.yml" \
            "-f docker-compose.yml -f deploy/compose/docker-compose.prod.yml"; do
            read -r -a chain_args <<<"$_chain"
            COMPOSE_PROFILES="*" docker compose "${chain_args[@]}" config --images 2>/dev/null || true
        done
        for _p in "${OPENTR_STOP_PROJECT_LABEL:-opentranscribe}" "${OPENTR_STOP_PROJECT_LABEL_ALT:-$(ot_compose_project)}"; do
            docker images --filter "label=com.docker.compose.project=${_p}" --format '{{.Repository}}:{{.Tag}}' 2>/dev/null || true
        done
    } | grep -v ':otfresh-' | grep -v ':<none>' | sort -u || true)"
    if [ -n "$_imgs" ]; then
        echo "$_imgs" | xargs -r docker rmi -f || true
    fi

    echo "✅ Complete purge finished. Everything removed."
}

# rebuild-backend: rebuild and recreate the services built from the backend image, in place.
# shellcheck disable=SC2034  # NAS_FLAG and WITH_ENGINE_SWEEP_FLAG are read by add_nas_overlay and engine_configure
opentr_cmd_rebuild_backend() {
    echo "🔨 Rebuilding backend services..."
    detect_and_configure_hardware

    # Parse optional flags so NAS-configured deployments keep their mounts.
    NAS_FLAG=""
    WITH_ENGINE_SWEEP_FLAG=""
    shift || true # drop "rebuild-backend"
    while [ $# -gt 0 ]; do
        case "$1" in
            --nas)
                NAS_FLAG="--nas"
                shift
                ;;
            *)
                echo "❌ rebuild-backend: unknown option '$1' (it rebuilds the default dev stack only; for a --fresh stack re-run: ./opentr.sh start dev --fresh <name>)" >&2
                exit 2
                ;;
        esac
    done

    # Build compose file list. --no-deps on the docker compose command below
    # prevents cascade recreation of postgres/minio/opensearch, but the
    # overlay order still has to be correct so the backend containers get
    # the right env (e.g. host URLs) under NAS mode.
    COMPOSE_FILES="-f docker-compose.yml -f deploy/compose/dev/docker-compose.dev.yml"

    # Add GPU overlay if NVIDIA GPU is detected
    add_gpu_overlay

    # Add NAS/NVMe storage overlay (honors --nas or auto-detected env vars).
    # Without this, rebuilt backend containers would come up bound to default
    # docker volumes instead of the user's NAS/NVMe paths -- data would
    # appear missing even though it's still on disk.
    add_nas_overlay

    # The engine's secret, models directory and GPU file. The workers' engine wiring is in
    # docker-compose.yml, so a rebuilt worker always keeps OT_ENGINE_URL and the secret.
    engine_configure

    # --no-deps keeps postgres/minio/opensearch/redis containers exactly as
    # they were running. Only rebuild + recreate the services that actually
    # consume backend code -- every service in deploy/compose/dev/docker-compose.dev.yml
    # built from `image: opentranscribe-backend:latest`. celery-redaction was
    # missing from this list for a while: it shares the image but has its own
    # entry, so it silently kept running stale code after every rebuild until
    # something recreated it another way.
    #
    # `ot-engine` is deliberately NOT in this list: it is its own image, so a Python-side
    # change cannot affect it. Rebuild it with `./opentr.sh build` / `start dev`.
    # No `set -e` in this script (see header) -- `docker compose up` failing
    # (e.g. a pip/npm resolver conflict in the image build) would otherwise
    # fall straight through to the "rebuilt successfully" message below with
    # nothing having checked its exit code. Confirmed live during v0.5.1
    # dependency maintenance (#940): a broken requirements.txt pin failed the
    # build every time, and this reported success every time anyway.
    local -a compose_args
    read -r -a compose_args <<<"$COMPOSE_FILES"
    if ! docker compose "${compose_args[@]}" up -d --build --no-deps \
        backend celery-worker celery-download-worker celery-cpu-worker \
        celery-redaction celery-cloud-asr-worker celery-nlp-worker \
        celery-embedding-worker celery-beat flower internal-rpc; then
        echo "❌ Backend rebuild failed (docker compose build/up exited non-zero) -- see the output above."
        exit 1
    fi

    # celery-worker-gpu-scaled (profile gpu-scale) shares the same image too, but is scale:0 /
    # profile-gated -- only rebuild it if it is actually running, so a plain
    # rebuild-backend never starts a GPU worker profile nobody activated.
    gpu_service="celery-worker-gpu-scaled"
    container="${COMPOSE_PROJECT_NAME:-opentranscribe}-${gpu_service}"
    # `-q` already emits ids only, so a non-empty capture IS the test — no grep, and
    # therefore no `grep -q`/pipefail inversion (docker_runtime_has_nvidia's header).
    if [ -n "$(docker ps --filter "name=^${container}$" --filter "status=running" -q)" ]; then
        echo "🎯 ${gpu_service} is active — rebuilding it too"
        if ! COMPOSE_PROFILES="gpu-scale" docker compose "${compose_args[@]}" up -d --build --no-deps "$gpu_service"; then
            echo "❌ Rebuild of ${gpu_service} failed -- it is still running the OLD image. See the output above."
            exit 1
        fi
    fi

    # Fix pipeline_scratch volume permissions in case it was recreated.
    fix_volume_permissions

    echo "✅ Backend services rebuilt successfully."
}
