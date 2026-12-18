#!/usr/bin/env bash
# The fresh deployment commands of opentr.sh: its compose chain, stop, status, list, data-paths
# and the one destructive op, fresh-destroy.
# Sourced by opentr.sh, never run on its own.

# Build the compose-file chain used to address a fresh deployment for
# stop/status/destroy. Mirrors the dev chain (base + override + gpu), plus any
# aux overlays the deployment was started with, plus the generated
# container_name overlay LAST so its re-pinning wins. NAS is never included.
fresh_compose_chain() {
    local name="$1"
    local chain="-f docker-compose.yml -f deploy/compose/dev/docker-compose.dev.yml" aux
    # A prod deployment records deploy/compose/docker-compose.prod.yml (+ local.yml) in .aux: they replace the dev
    # override and must stay ahead of the GPU/nginx/PKI overlays, as in start_app (#1264 item 5).
    if [ "$(fresh_read_aux "$name" | grep -cx 'deploy/compose/docker-compose.prod.yml')" -gt 0 ]; then
        chain="-f docker-compose.yml -f deploy/compose/docker-compose.prod.yml"
        [ "$(fresh_read_aux "$name" | grep -cx 'deploy/compose/docker-compose.local.yml')" -gt 0 ] && chain="$chain -f deploy/compose/docker-compose.local.yml"
    fi
    [ -f "deploy/compose/docker-compose.gpu.yml" ] && chain="$chain -f deploy/compose/docker-compose.gpu.yml"
    while IFS= read -r aux; do
        case "$aux" in deploy/compose/docker-compose.prod.yml | deploy/compose/docker-compose.local.yml) continue ;; esac
        [ -n "$aux" ] && [ -f "$aux" ] && chain="$chain -f $aux"
    done < <(fresh_read_aux "$name")
    [ -f "${FRESH_OVERLAY_DIR}/${name}.yml" ] && chain="$chain -f ${FRESH_OVERLAY_DIR}/${name}.yml$(fresh_synonyms_chain "$name")"
    echo "$chain"
}

# `stop --fresh [name]` — stop a fresh deployment's containers (volumes kept).
fresh_stop() {
    local name
    name="$(fresh_sanitize_name "$1")"
    local proj
    proj="$(fresh_project_name "$name")"
    local chain
    chain="$(fresh_compose_chain "$name")"
    echo "🛑 Stopping fresh deployment '${name}' (project ${proj})..."
    # Drain CUDA-holding workers before `down` reaches them (issue #782) -- same reasoning
    # as the main dev stack's stop path, scoped to this isolated project only.
    COMPOSE_PROJECT_NAME="$proj" ot_drain_gpu_workers "$chain"
    # --remove-orphans so an aux container from an earlier start with a --with-*
    # flag that is no longer recorded still comes down. Safe: the project is
    # isolated by construction, so nothing outside this deployment can be hit.
    local -a chain_args
    read -r -a chain_args <<<"$chain"
    COMPOSE_PROJECT_NAME="$proj" ot_rm_anonymous_volumes down "${chain_args[@]}"
    COMPOSE_PROJECT_NAME="$proj" COMPOSE_PROFILES="*" docker compose "${chain_args[@]}" down --remove-orphans 2>/dev/null || true
    echo "✅ Stopped. Volumes preserved — use 'fresh-destroy ${name}' to remove them."
}

# `status --fresh [name]` — show a fresh deployment's containers.
fresh_status() {
    local name
    name="$(fresh_sanitize_name "$1")"
    local proj
    proj="$(fresh_project_name "$name")"
    local chain
    chain="$(fresh_compose_chain "$name")"
    local offset
    offset="$(fresh_read_offset "$name")"
    if [ "$offset" -ne 0 ]; then
        echo "📊 Fresh deployment '${name}' (project ${proj}, port offset +${offset}):"
    else
        echo "📊 Fresh deployment '${name}' (project ${proj}, standard dev ports):"
    fi
    local -a chain_args
    read -r -a chain_args <<<"$chain"
    COMPOSE_PROJECT_NAME="$proj" docker compose "${chain_args[@]}" ps 2>/dev/null || true
}

# `data-paths` subcommand — print resolved live data locations so nothing gets
# deleted by accident. Read-only; never starts or stops anything.
print_data_paths() {
    resolve_data_paths
    echo "📍 OpenTranscribe data locations"
    echo "--------------------------------"
    if [ "$DP_NAS_ACTIVE" = "true" ]; then
        echo "NAS/bind overlay: ACTIVE (deploy/compose/docker-compose.nas.yml auto-loads from .env)"
        echo ""
        echo "⚠️  LIVE BIND-MOUNTED DATA — DO NOT delete or 'clean up' these paths:"
        echo "   MinIO media:  ${MINIO_NAS_PATH:-<unset> (default /mnt/nas/opentranscribe-minio)}"
        echo "   PostgreSQL:   ${POSTGRES_DATA_PATH:-<unset> (default /mnt/nvm/opentranscribe/pg)}"
        echo "   OpenSearch:   ${OPENSEARCH_DATA_PATH:-<unset> (default /mnt/nvm/opentranscribe/os)}"
        echo ""
        echo "   These dirs carry a '.opentranscribe-live-data' marker after a non-fresh start."
    else
        echo "NAS/bind overlay: INACTIVE — data lives in Docker NAMED VOLUMES (project 'opentranscribe'):"
        echo "   opentranscribe_postgres_data, opentranscribe_minio_data,"
        echo "   opentranscribe_opensearch_data, opentranscribe_redis_data"
        echo "   (inspect with: docker volume ls | grep opentranscribe)"
    fi
    echo ""
    echo "Fresh deployments (isolated, never touch the above):"
    if [ -d "$FRESH_OVERLAY_DIR" ] && ls "${FRESH_OVERLAY_DIR}"/*.yml >/dev/null 2>&1; then
        local f n
        for f in "${FRESH_OVERLAY_DIR}"/*.yml; do
            # *-ports.yml is a stale pre-#343 artifact, not a deployment (see #343).
            # *-baked.yml is the --no-bindmount volumes overlay (#55), also not its own deployment.
            case "$f" in *-ports.yml | *-baked.yml) continue ;; esac
            n="$(basename "$f" .yml)"
            echo "   otfresh-${n} → named volumes otfresh-${n}_{postgres,minio,opensearch,redis}_data"
        done
    else
        echo "   (none — create with ./opentr.sh start dev --fresh <name>)"
    fi
}

# `fresh-list` — list all known fresh deployments (by generated overlay) plus
# their running containers and volumes. `--names`: bare names only (scripts/release/release-tidy.sh).
fresh_list() {
    local names_only=false
    [ "${1:-}" = "--names" ] && names_only=true
    $names_only || echo "🧪 Fresh deployments:"
    if [ -d "$FRESH_OVERLAY_DIR" ] && ls "${FRESH_OVERLAY_DIR}"/*.yml >/dev/null 2>&1; then
        local f n proj running offset ports
        for f in "${FRESH_OVERLAY_DIR}"/*.yml; do
            # *-ports.yml is a stale pre-#343 artifact, not a deployment (see #343).
            # *-baked.yml is the --no-bindmount volumes overlay (#55), also not its own deployment —
            # skip both or fresh_project_name mangles the suffix into a bogus second entry.
            case "$f" in *-ports.yml | *-baked.yml) continue ;; esac
            n="$(basename "$f" .yml)"
            if $names_only; then
                echo "$n"; continue
            fi
            proj="$(fresh_project_name "$n")"
            running="$(docker ps --filter "label=com.docker.compose.project=${proj}" --format '{{.Names}}' 2>/dev/null | wc -l | tr -d ' ')"
            offset="$(fresh_read_offset "$n")"
            if [ "$offset" -ne 0 ]; then
                ports="port offset +${offset} → frontend $((${FRONTEND_PORT:-5173} + offset)), backend $((${BACKEND_PORT:-5174} + offset))"
            else
                ports="standard dev ports"
            fi
            echo "  • ${n}  (project ${proj}, ${running} container(s) running, ${ports})"
        done
    elif ! $names_only; then
        echo "  (none — create with ./opentr.sh start dev --fresh <name>)"
    fi
    $names_only && return 0
    echo ""
    echo "Fresh named volumes:"
    docker volume ls --format '{{.Name}}' 2>/dev/null | grep '^otfresh-' || echo "  (none)"
}

# `fresh-destroy <name>` — the ONLY destructive fresh op. Removes containers AND
# named volumes for one fresh deployment after explicit y/N confirmation. Never
# touches any bind path.
fresh_destroy() {
    local raw="$1"
    # "yes" = `--yes`: skip the prompt. Without it a backgrounded or piped shell has no answer
    # to read, and the prompt used to treat that as "cancelled" and exit 0 -- a destroy that
    # reported success without happening.
    local assume_yes="${2:-}"
    local keep_images="${3:-}" # "yes" = `--keep-images`: leave the otfresh-<name> image tags
    if [ -z "$raw" ]; then
        echo "❌ Usage: ./opentr.sh fresh-destroy <name> [--yes] [--keep-images]"
        exit 1
    fi
    local name
    name="$(fresh_sanitize_name "$raw")"
    local proj
    proj="$(fresh_project_name "$name")"
    local chain
    chain="$(fresh_compose_chain "$name")"

    local vols
    vols="$(docker volume ls --format '{{.Name}}' 2>/dev/null | grep "^${proj}_" || true)"
    local containers
    containers="$(docker ps -a --filter "label=com.docker.compose.project=${proj}" --format '{{.Names}}' 2>/dev/null || true)"

    echo "⚠️  About to DESTROY fresh deployment '${name}' (project ${proj})."
    echo ""
    echo "   Containers to remove:"
    if [ -n "$containers" ]; then echo "$containers" | sed 's/^/     - /'; else echo "     (none)"; fi
    echo "   Named volumes to remove:"
    if [ -n "$vols" ]; then echo "$vols" | sed 's/^/     - /'; else echo "     (none)"; fi
    echo "   Generated files to remove:"
    # <name>.yml = container_name overlay, <name>.offset = recorded --port-offset,
    # <name>.aux = recorded aux overlays (#347),
    # <name>-ports.yml = stale pre-#343 port overlay (see #343),
    # <name>-baked.yml = --no-bindmount volumes overlay (#55).
    ls "${FRESH_OVERLAY_DIR}/${name}.yml" "${FRESH_OVERLAY_DIR}/${name}.offset" \
        "${FRESH_OVERLAY_DIR}/${name}.aux" \
        "${FRESH_OVERLAY_DIR}/${name}-ports.yml" \
        "${FRESH_OVERLAY_DIR}/${name}-baked.yml" 2>/dev/null | sed 's/^/     - /' || true
    # The engine's own secret and models directory (engine_fresh_pin) are a directory tree,
    # not a small generated file, so they are listed separately from the glob above; deleting
    # them is what stops a --fresh stack from leaking that tree on every destroy (#347).
    local engine_dir
    engine_dir="${FRESH_OVERLAY_DIR}/$(fresh_sanitize_name "$name")/engine"
    if [ -d "$engine_dir" ]; then
        echo "   Isolated models directory to remove:"
        echo "     - $engine_dir"
    fi
    fresh_images_announce "$proj" "$keep_images" # scripts/lib/fresh-images.sh
    echo ""
    echo "   This touches ONLY this isolated project and its own directories — no LIVE"
    echo "   bind paths, no other stack."
    if [ "$assume_yes" = "yes" ]; then
        echo "   --yes: proceeding without confirmation."
    else
        printf "   Proceed? (y/N) "
        local confirm=""
        if ! read -r confirm; then
            echo ""
            echo "❌ No answer to read (no tty?): NOTHING was destroyed. Pass --yes to confirm" >&2
            echo "   non-interactively: ./opentr.sh fresh-destroy ${name} --yes" >&2
            return 1
        fi
        if [[ ! "$confirm" =~ ^[Yy]$ ]]; then
            echo "❌ Destroy cancelled."
            return 0
        fi
    fi

    # COMPOSE_PROFILES="*" (supported since Compose v2.24) is load-bearing here, not
    # cosmetic: `docker compose down` only tears down services whose profile is ACTIVE
    # for THIS invocation, not services that merely exist in the project. A --fresh
    # deployment started with --gpu-scale (or any other
    # `profiles:`-gated service, e.g. celery-worker-gpu-scaled) leaves that container
    # AND its named volumes running after a `fresh-destroy` that printed success —
    # reproduced live 2026-09-05: `otfresh-xcard711-celery-worker-gpu-scaled` stayed
    # "Up" and `otfresh-xcard711_pipeline_scratch` stayed mounted after this function
    # reported "destroyed", because the down call carried no COMPOSE_PROFILES at all.
    # Exactly the class of leak #347 closed for `--with-llm-test`'s vLLM container --
    # profile-gated services need the same treatment here, generically, rather than
    # enumerating every profile this repo happens to define today.
    # Drain CUDA-holding workers before the destructive `down -v` below (issue #782).
    COMPOSE_PROJECT_NAME="$proj" ot_drain_gpu_workers "$chain"

    local _down_rc=0
    local -a chain_args
    read -r -a chain_args <<<"$chain"
    COMPOSE_PROJECT_NAME="$proj" COMPOSE_PROFILES="*" docker compose "${chain_args[@]}" down -v --remove-orphans 2>/dev/null || _down_rc=$?

    # The NETWORK is the third leak in this function (issue #772), and it was the one
    # resource with no explicit reclaim step: volumes and image tags each get one below,
    # the network got only whatever `down` managed. `down`'s failure was discarded by
    # `2>/dev/null || true`, so a network it could not remove was indistinguishable from
    # one it did — and unlike a leaked container, nothing later makes the leak visible.
    #
    # It is not hypothetical and it is not cheap: ELEVEN accumulated on this host, each
    # holding a /16 out of Docker's default pool (172.17-172.31), until
    # `docker network create` began failing HOST-WIDE with "all predefined address pools
    # have been fully subnetted" — blocking unrelated projects and a release task, with
    # nothing pointing back here.
    #
    # ⚠️ Removal genuinely can fail for a reason we cannot fix: Docker reports
    # `has active endpoints` while the network shows `containers=0` and no container,
    # running or stopped, is attached. That is a stale endpoint record and it survives
    # teardown; only a daemon restart clears it. So the goal here is NOT to guarantee
    # removal — it is to make the failure LOUD and name the cost, while the operator can
    # still act, instead of discovering it weeks later as an unrelated host-wide error.
    local _net="${proj}_default"
    if docker network inspect "$_net" >/dev/null 2>&1; then
        if docker network rm "$_net" >/dev/null 2>&1; then
            echo "  removed leftover network ${_net}"
        else
            echo "⚠️  network ${_net} could NOT be removed and is now leaked." >&2
            echo "    It still holds a subnet from Docker's default pool. Enough of these and" >&2
            echo "    \`docker network create\` fails host-wide for every project on this machine." >&2
            echo "    Check: docker network inspect ${_net} --format '{{len .Containers}}'" >&2
            echo "    If that prints 0, the endpoints are stale and only a Docker daemon restart" >&2
            echo "    clears them — \`docker network prune\` uses the same path and will also fail." >&2
        fi
    fi

    # A non-zero `down` is worth saying out loud even when the network came away cleanly:
    # it means something in the teardown did not do what it said, and every check below
    # this point is then reporting on a partial teardown.
    if [ "$_down_rc" -ne 0 ]; then
        echo "⚠️  \`docker compose down\` exited ${_down_rc} for ${proj} — teardown may be incomplete." >&2
        echo "    Re-run: ./opentr.sh fresh-destroy ${name}   (or inspect: docker ps -a --filter label=com.docker.compose.project=${proj})" >&2
    fi

    # Catch any stragglers the compose chain didn't own.
    if [ -n "$vols" ]; then
        echo "$vols" | xargs -r docker volume rm 2>/dev/null || true
    fi
    fresh_images_reclaim "$proj" "$keep_images"
    rm -f "${FRESH_OVERLAY_DIR}/${name}.yml" "${FRESH_OVERLAY_DIR}/${name}.offset" \
        "${FRESH_OVERLAY_DIR}/${name}.aux" \
        "${FRESH_OVERLAY_DIR}/${name}-ports.yml" \
        "${FRESH_OVERLAY_DIR}/${name}-baked.yml" 2>/dev/null || true

    # Reclaim the isolated engine directory (see the listing comment above). A bare `rm -rf ...
    # || true` cannot remove a tree that `fresh_prepare_owned_dir` chowned to CONTAINER_UID_GID
    # (root, on a host with no subuid mapping for that gid) — it fails AND leaves every byte in
    # place, but the `|| true` swallowed that as if there had been nothing to do, so the success
    # line below printed while the tree stayed on disk (adversarial-audit finding: the #347
    # leak). Retry once with the same helper-container chown fix_model_cache_permissions uses for
    # the identical ownership hazard, then report what is ACTUALLY true on disk — never a
    # fixed success line regardless of outcome.
    local engine_dir_left=""
    if [ -d "$engine_dir" ]; then
        rm -rf "$engine_dir" 2>/dev/null || true
        if [ -d "$engine_dir" ] && command -v docker &>/dev/null; then
            local dir_abs
            dir_abs="$(cd "$engine_dir" && pwd)"
            docker run --rm --entrypoint chown --user 0:0 -v "${dir_abs}:/reclaim" "${OT_HELPER_IMAGE:?set by scripts/lib/common.sh}" \
                -R "$(id -u):$(id -g)" /reclaim >/dev/null 2>&1 || true
            rm -rf "$engine_dir" 2>/dev/null || true
        fi
        [ -d "$engine_dir" ] && engine_dir_left="$engine_dir"
    fi
    # Reclaim the synonyms directory, then drop the now-empty per-deployment parent
    # (.fresh/<name>/) too; `rmdir` refuses a non-empty directory (scripts/lib/fresh-synonyms.sh).
    [ -n "$engine_dir_left" ] || fresh_synonyms_reclaim "$name"

    if [ -n "$engine_dir_left" ]; then
        echo "⚠️  Fresh deployment '${name}' destroy INCOMPLETE: containers, volumes and generated"
        echo "   files were removed, but the isolated engine directory could not be"
        echo "   reclaimed — even after a docker-based chown attempt (likely root-owned from a"
        echo "   container that provisioned it, with no docker daemon access to fix it here):"
        echo "     - $engine_dir_left"
        echo "   Remove it by hand (e.g. 'sudo rm -rf ${engine_dir_left}') to reclaim the space."
    else
        echo "✅ Fresh deployment '${name}' destroyed (containers + volumes + generated files)."
    fi
}
