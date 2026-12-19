#!/usr/bin/env bash
# Fresh (isolated) deployment helpers for opentr.sh: names, generated container_name overlays,
# port offsets and the recorded aux overlays.
# Sourced by opentr.sh, never run on its own.
# shellcheck disable=SC2034  # the arrays set here are read by opentr-start.sh and opentr-fresh-ops.sh

#######################
# FRESH DEPLOYMENT HELPERS
#######################
# A "fresh" deployment is a fully isolated stack: its own compose project name
# (otfresh-<name>) so containers AND named volumes never collide with the real
# dev/prod deployment, the NAS overlay is NEVER loaded (so the live bind-mounted
# data at MINIO_NAS_PATH/POSTGRES_DATA_PATH/OPENSEARCH_DATA_PATH is untouched),
# and container_name collisions with the hard-coded opentranscribe-* names are
# resolved by a generated overlay (.fresh/<name>.yml) that re-pins every
# container_name to otfresh-<name>-*.

# Directory holding generated per-deployment overlays (gitignored).
FRESH_OVERLAY_DIR=".fresh"

# Services in docker-compose.yml that hard-code a container_name. These must be
# re-pinned in fresh mode so `docker exec opentranscribe-postgres` can't hit the
# wrong container and teardown stays deterministic. The gpu-scale
# worker already uses ${COMPOSE_PROJECT_NAME}-* in the base file, so the project
# name namespaces those automatically — they're intentionally omitted here.
FRESH_NAMED_SERVICES=(
    postgres minio redis opensearch migrate backend
    celery-worker celery-download-worker celery-cpu-worker celery-redaction
    celery-cloud-asr-worker celery-nlp-worker celery-embedding-worker celery-beat
    frontend flower docs
)

# Sanitize a fresh deployment name to a safe slug (lowercase alnum + dashes).
fresh_sanitize_name() {
    local raw="${1:-default}"
    local slug
    slug="$(echo "$raw" | tr '[:upper:]' '[:lower:]' | tr -cs 'a-z0-9' '-' | sed 's/^-//;s/-$//')"
    echo "${slug:-default}"
}

# Project name for a fresh deployment.
fresh_project_name() {
    echo "otfresh-$(fresh_sanitize_name "$1")"
}

# Aux test overlays that hard-code a container_name. Their services are added to
# the generated overlay ONLY when the matching --with-* flag is passed — an
# overlay entry for a service no compose file defines makes `up` fail (issue
# #347). deploy/compose/dev/docker-compose.keycloak.yml is absent on purpose: it declares no
# container_name, so the project name already namespaces it.
FRESH_LDAP_SERVICES=(lldap)
# Mock LLM provider (--with-mock-llm). Isolated like every other aux overlay so
# a fresh stack cannot collide with the main one on port 5199.
FRESH_MOCK_LLM_SERVICES=(mock-llm)
# Mock cloud ASR provider (--with-mock-asr). Isolated like every other aux
# overlay so a fresh stack cannot collide with the main one on port 5198.
FRESH_MOCK_ASR_SERVICES=(mock-asr)

# Create (idempotently) and correctly own a host directory a fresh deployment bind-mounts
# (its synonyms directory, its engine models directory) BEFORE `compose up` ever runs. Must
# happen host-side, first: an absent bind-mount source is auto-created by dockerd as
# root-owned the instant the container starts, and the container user (uid 1000) then cannot
# write it. Two tiers: a Docker helper container, then a direct chown fallback.
fresh_prepare_owned_dir() {
    local dir="$1"
    mkdir -p "$dir"
    # docker -v reads a relative source as a VOLUME NAME and refuses it, so the helper
    # container (and with it the ownership fix) never ran for the .fresh/<name>/ path.
    dir="$(cd "$dir" && pwd -P)"
    local owner
    owner=$(stat -c '%u' "$dir" 2>/dev/null || stat -f '%u' "$dir" 2>/dev/null || echo "unknown")
    [ "$owner" = "1000" ] && return 0
    if command -v docker &>/dev/null &&
        docker run --rm --entrypoint sh --user 0:0 -v "$dir:/models" "${OT_HELPER_IMAGE:?set by scripts/lib/common.sh}" \
            -c "chown -R ${CONTAINER_UID_GID:-1000:999} /models && chmod -R 755 /models" \
            >/dev/null 2>&1; then
        return 0
    fi
    if chown -R "${CONTAINER_UID_GID:-1000:999}" "$dir" 2>/dev/null && chmod -R 755 "$dir" 2>/dev/null; then
        return 0
    fi
    echo "⚠️  Warning: could not fix ownership of fresh directory: $dir"
    echo "   If the container cannot write it, chown it to ${CONTAINER_UID_GID:-1000:999} manually."
    return 1
}
FRESH_SMB_SERVICES=(smb-test)
FRESH_MONITORING_SERVICES=(prometheus grafana alertmanager node-exporter)
# Real GPU-backed LLM (--with-llm-test). This was the ONE aux overlay #347 never
# covered, and it is the worst one to leave out: both services hard-code a
# container_name AND publish a loopback port, so a fresh stack silently collided
# with the main one on `opentranscribe-llm-test-vllm` / 5195 — and because the
# services were never recorded in the deployment's `.aux` file, `fresh-destroy`
# walked straight past them and left a multi-GB vLLM holding a GPU.
#
# `llm-test-ollama` sits behind a compose profile and is not started by the flag
# alone, but it is listed anyway: the overlay re-pins names for services that
# exist in the compose files, and omitting it would leave the profile route
# un-isolated for anyone who does opt in.
#
# ⚠️ LLM_TEST_GPU_DEVICE_ID is deliberately NOT offset — see the port-offset
# banner. A fresh stack gets its own container and port, but the operator still
# chooses the card.
FRESH_LLM_TEST_SERVICES=(llm-test-vllm llm-test-ollama)

# Generate (idempotently) the container_name override overlay for a fresh
# deployment and echo its path. Re-pins every hard-coded container_name to
# otfresh-<name>-* so there is zero collision with the real opentranscribe-*
# containers. Compose cannot UNSET container_name via an overlay, so we set an
# explicit per-service value instead.
#
# $1 = deployment name; remaining args = extra aux-overlay service names to
# re-pin (see FRESH_*_SERVICES above).
fresh_generate_overlay() {
    local name="$1"
    local offset="$2"
    shift 2
    local aux_services=("$@")
    local proj
    proj="$(fresh_project_name "$name")"
    mkdir -p "$FRESH_OVERLAY_DIR"
    local file="${FRESH_OVERLAY_DIR}/${name}.yml"
    {
        echo "# AUTO-GENERATED by opentr.sh for fresh deployment '${name}'."
        echo "# Re-pins every hard-coded container_name to ${proj}-* so this"
        echo "# isolated stack never collides with the real opentranscribe-* stack."
        echo "# Safe to delete; regenerated on demand. Do NOT edit by hand."
        echo "services:"
        local svc
        for svc in "${FRESH_NAMED_SERVICES[@]}" ${aux_services[@]+"${aux_services[@]}"}; do
            echo "  ${svc}:"
            echo "    container_name: ${proj}-${svc}"
            if [ "$svc" = "frontend" ] && [ "${ENVIRONMENT:-dev}" != "prod" ]; then
                # Two Vite dev servers running side by side (this fresh stack +
                # the main one) share the host's fs.inotify.max_user_instances
                # (128 on this host) and the second one dies with EMFILE watching
                # vite.config.ts (issue #961b). Raising the sysctl needs root;
                # polling doesn't, and a --fresh stack is BY DEFINITION the second
                # watcher, so it is the one that switches. CHOKIDAR_INTERVAL is
                # tunable via the invoking shell's environment before `start`.
                echo "    environment:"
                echo "      - CHOKIDAR_USEPOLLING=true"
                echo "      - CHOKIDAR_INTERVAL=${CHOKIDAR_INTERVAL:-300}"
            fi
            if [ "$svc" = "backend" ] && [ -n "$offset" ] && [ "$offset" != "0" ] && [ "${ENVIRONMENT:-dev}" != "prod" ]; then
                # A --port-offset stack is served from an OFFSET Vite origin
                # (http://localhost:<5173+offset>), but backend/app/core/config.py's
                # CORS_ORIGINS default is the two UNOFFSET dev URLs. The WebSocket
                # handshake's origin check (origin_is_allowed,
                # backend/app/api/websockets/handshake.py — #903's anti-hijacking fix, kept
                # exact-match on purpose) then rejects every connection from this
                # stack with 403 (issue #968). Fix is the allowlist, not the check:
                # append this stack's own offset origins to the two defaults.
                #
                # JSON array, never a comma-separated string: pydantic-settings
                # JSON-decodes a `list[str]` env var BEFORE the field's
                # `mode="before"` validator runs, so a comma-separated value raises
                # `SettingsError` at backend startup (measured while triaging this).
                local _fe_port="${FRONTEND_PORT:-5173}"
                # FRESH_EXTRA_CORS_ORIGINS (comma-separated) adds further cross-origin callers.
                # A LAN address of this stack's own Vite server (http://10.0.0.5:${_fe_port}) does
                # not need it: the dev proxy forwards the browser's Host, so the WebSocket check's
                # same-origin rule admits it.
                local _extra=""
                local _o
                while IFS= read -r _o; do
                    [ -n "$_o" ] && _extra+=",\"${_o}\""
                done < <(printf '%s\n' "${FRESH_EXTRA_CORS_ORIGINS:-}" | tr ',' '\n')
                echo "    environment:"
                echo "      - CORS_ORIGINS=[\"http://localhost:5173\",\"http://127.0.0.1:5173\",\"http://localhost:${_fe_port}\",\"http://127.0.0.1:${_fe_port}\"${_extra}]"
            fi
        done
    } >"$file"
    # Pre-#343 deployments also generated a <name>-ports.yml overlay that added a
    # SECOND `ports:` list; compose appends those, so the base port stayed bound.
    # Ports are env-var driven now — drop the stale file so nothing picks it up.
    rm -f "${FRESH_OVERLAY_DIR}/${name}-ports.yml"
    echo "$file"
}

# Services deploy/compose/dev/docker-compose.dev.yml bind-mounts ./backend:/app into for
# hot-reload (issue #55). --no-bindmount replaces each one's volumes so the
# fresh stack runs the built image instead of whatever is on disk.
# celery-worker-gpu-scaled is profile-gated (gpu-scale) and simply won't
# appear in `docker compose config` when their flag wasn't passed — no special
# casing needed here for that.
FRESH_BAKED_SERVICES=(
    migrate backend
    celery-worker celery-download-worker celery-cpu-worker celery-redaction
    celery-cloud-asr-worker celery-nlp-worker celery-embedding-worker celery-beat
    celery-worker-gpu-scaled internal-rpc
)

# Generate (idempotently) the "baked image" overlay for `--no-bindmount` and
# echo its path. For every service in FRESH_BAKED_SERVICES, replaces its
# `volumes:` (via the `!override` YAML tag, Compose >=2.24) with the list
# `docker compose config` already resolved for THIS deployment, minus the
# ./backend:/app bind and its /app/venv exclusion — and drops `--reload` from
# any command that has it (only `backend`'s), swapping in backend/scripts/api-start.sh (multi-worker).
#
# `!override` is required, not a nicety: compose MERGES a plain `volumes:`
# key across files rather than replacing it, so an overlay listing fewer
# volumes would only ADD to the bind, never remove it (the same trap as the
# ports overlay, issue #343). And the replacement list is machine-generated,
# never hand-transcribed, because each service also carries model-cache /
# pipeline_scratch / transcription-temp mounts a hand-written list would
# silently drop, forcing a ~2.5GB model re-download.
#
# $1 = deployment name. $2 = the compose "-f a.yml -f b.yml ..." chain already
# assembled for this deployment (GPU/aux overlays and the fresh container_name
# overlay all included) — the baked overlay must reflect exactly what would
# otherwise be `up`'d, so it has to be generated from that same chain rather
# than a hand-picked subset of files.
fresh_generate_baked_overlay() {
    local name="$1"
    local files="$2"
    if ! command -v jq >/dev/null 2>&1; then
        echo "❌ --no-bindmount needs 'jq' to read the resolved compose config (not found on PATH)." >&2
        exit 1
    fi
    mkdir -p "$FRESH_OVERLAY_DIR"
    local file="${FRESH_OVERLAY_DIR}/${name}-baked.yml"
    local resolved
    local -a files_args
    read -r -a files_args <<<"$files"
    # stdout only: compose prints warnings (unset variables, ...) on stderr, and folding them
    # into the JSON made jq reject it, so every service was skipped and the overlay came out
    # empty -- a "baked" stack that still bind-mounted ./backend.
    if ! resolved="$(docker compose "${files_args[@]}" config --format json 2>/dev/null)" ||
        ! jq -e . >/dev/null 2>&1 <<<"$resolved"; then
        echo "❌ --no-bindmount: 'docker compose config' failed while generating the baked overlay:" >&2
        docker compose "${files_args[@]}" config --format json 2>&1 >/dev/null | tail -20 >&2
        exit 1
    fi
    {
        echo "# AUTO-GENERATED by opentr.sh (--no-bindmount) for fresh deployment '${name}'."
        echo "# Replaces each service's volumes: (via !override — a plain key MERGES"
        echo "# instead of replacing, issue #343's trap again) with the list already"
        echo "# resolved by 'docker compose config' minus the ./backend:/app hot-reload"
        echo "# bind and its /app/venv exclusion, and drops --reload from any command"
        echo "# that has it. Every other mount (model caches, pipeline_scratch,"
        echo "# transcription-temp) is carried over unchanged because it came FROM the"
        echo "# resolved config, not a hand-written list. Safe to delete; regenerated"
        echo "# on demand. Do NOT edit by hand."
        echo "services:"
        local svc vols has_reload
        for svc in "${FRESH_BAKED_SERVICES[@]}"; do
            if ! jq -e --arg svc "$svc" '.services[$svc] != null' >/dev/null 2>&1 <<<"$resolved"; then
                continue # not part of this deployment (e.g. the gpu-scale worker when it's off)
            fi
            echo "  ${svc}:"
            vols="$(jq -r --arg svc "$svc" '
        .services[$svc].volumes[]?
        | select(.target != "/app" and .target != "/app/venv")
        | select(.source != null)
        | "\(.source):\(.target)"
      ' <<<"$resolved")"
            if [ -n "$vols" ]; then
                echo "    volumes: !override"
                while IFS= read -r v; do
                    echo "      - ${v}"
                done <<<"$vols"
            else
                # A bare "volumes: !override" with nothing under it parses as YAML
                # null, and compose rejects that with "must be a list" — celery-beat
                # hits this: its only mount today IS ./backend:/app, so filtering it
                # out empties the list. Explicit empty flow sequence keeps it a list.
                echo "    volumes: !override []"
            fi
            has_reload="$(jq -r --arg svc "$svc" '(.services[$svc].command // []) | any(. == "--reload")' <<<"$resolved")"
            if [ "$has_reload" = "true" ]; then
                # Baked stacks run the shipped process model (api-start.sh), not dev's single --reload process.
                printf '    command: ["/app/scripts/api-start.sh"]\n    environment:\n      UVICORN_WORKERS: "${UVICORN_WORKERS:-2}"\n'
            fi
        done
    } >"$file"
    echo "$file"
}

# Resolve and export the host ports a fresh stack publishes, offset by $1.
# Remaining args are "VAR=default" pairs. A value already in the environment
# (i.e. set in .env) is the base the offset applies to, so an operator's custom
# port layout is preserved. Sets FRESH_RESOLVED_PORTS ("VAR:port" entries) for
# the pre-flight bind check and the startup banner.
FRESH_RESOLVED_PORTS=()
fresh_apply_port_offset() {
    local offset="$1"
    shift
    FRESH_RESOLVED_PORTS=()
    local entry var base current
    for entry in "$@"; do
        var="${entry%%=*}"
        base="${entry#*=}"
        current="${!var:-}"
        [[ "$current" =~ ^[0-9]+$ ]] || current="$base"
        export "${var}=$((current + offset))"
        FRESH_RESOLVED_PORTS+=("${var}:$((current + offset))")
    done
}

# Human-readable one-liner of the resolved ports, e.g. "frontend=5273 backend=5274".
fresh_port_summary() {
    local entry out=""
    for entry in "${FRESH_RESOLVED_PORTS[@]}"; do
        out="${out} $(echo "${entry%%:*}" | sed 's/_PORT$//' | tr '[:upper:]' '[:lower:]')=${entry#*:}"
    done
    echo "$out"
}

# File recording a deployment's port offset so `stop`, `status`, `fresh-list` and
# a later re-up all address the same ports without repeating --port-offset.
fresh_offset_file() {
    echo "${FRESH_OVERLAY_DIR}/${1}.offset"
}

# Echo a deployment's recorded port offset (0 when none recorded).
fresh_read_offset() {
    local file value=""
    file="$(fresh_offset_file "$1")"
    [ -f "$file" ] && value="$(tr -dc '0-9' <"$file")"
    echo "${value:-0}"
}

# Record (or clear, when 0) a deployment's port offset.
fresh_write_offset() {
    local name="$1"
    local offset="$2"
    mkdir -p "$FRESH_OVERLAY_DIR"
    if [ "$offset" -eq 0 ]; then
        rm -f "$(fresh_offset_file "$name")"
    else
        echo "$offset" >"$(fresh_offset_file "$name")"
    fi
}

# File recording which aux overlays (--with-ldap-test etc.) a deployment was
# started with, one compose filename per line. Without it, `stop`, `status` and
# `fresh-destroy` would address a chain that lacks those files while the
# generated overlay still re-pins their container_name — compose would reject
# the "service with no image" and the aux containers would survive teardown.
fresh_aux_file() {
    echo "${FRESH_OVERLAY_DIR}/${1}.aux"
}

# Echo a deployment's recorded aux overlay files (nothing when none recorded).
fresh_read_aux() {
    local file
    file="$(fresh_aux_file "$1")"
    [ -f "$file" ] && cat "$file"
    return 0
}

# Record (or clear, when none given) a deployment's aux overlay files.
fresh_write_aux() {
    local name="$1"
    shift
    mkdir -p "$FRESH_OVERLAY_DIR"
    if [ $# -eq 0 ]; then
        rm -f "$(fresh_aux_file "$name")"
    else
        printf '%s\n' "$@" >"$(fresh_aux_file "$name")"
    fi
}
