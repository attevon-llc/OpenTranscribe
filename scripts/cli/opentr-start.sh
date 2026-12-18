#!/usr/bin/env bash
# opentr.sh start: build the compose chain and bring the stack up.
# Sourced by opentr.sh, never run on its own.

start_app() {
    start_resolve_environment "${1:-}"
    shift "${START_ENV_SHIFT:-0}"

    parse_stack_options start "$@"
    image_source_init start

    # ── Fresh deployment mode ───────────────────────────────────────────────
    # Isolated project + named volumes; NAS overlay forced OFF; container_name
    # collisions resolved via a generated overlay. Real data is never touched.
    FRESH_PROJECT=""
    FRESH_OVERLAY=""
    # Dev builds are never published, so skip BuildKit's provenance/SBOM attestations (extra
    # manifest + SBOM scan per build; Docker docs, "Build attestations"). DEV ONLY: prod and the
    # release path (docker-build-push.sh) keep their default attestations.
    if [ "$ENVIRONMENT" = "dev" ]; then
        export BUILDX_NO_DEFAULT_ATTESTATIONS=1
    fi
    if [ -n "$FRESH_FLAG" ]; then
        if [ "$ENVIRONMENT" != "dev" ] && [ "$ENVIRONMENT" != "prod" ]; then
            echo "❌ --fresh is only supported in dev and prod mode (./opentr.sh start dev|prod --fresh [name])"
            exit 1
        fi
        FRESH_NAME="$(fresh_sanitize_name "$FRESH_NAME")"
        FRESH_PROJECT="$(fresh_project_name "$FRESH_NAME")"

        # Resolve port offset. Explicit --port-offset wins and is recorded; otherwise
        # reuse this deployment's recorded offset so a re-up lands on the same ports.
        # Default 0 → standard dev ports so conftest/e2e work unchanged.
        local _offset
        if [ -n "$PORT_OFFSET" ]; then
            _offset="$PORT_OFFSET"
            if ! [[ "$_offset" =~ ^[0-9]+$ ]]; then
                echo "❌ --port-offset must be a non-negative integer (got '$_offset')"
                exit 1
            fi
        else
            _offset="$(fresh_read_offset "$FRESH_NAME")"
            [ "$_offset" -ne 0 ] && echo "ℹ️  Reusing recorded port offset +${_offset} for '${FRESH_NAME}' (pass --port-offset 0 to reset)."
        fi

        # Export the *_PORT variables the base compose files interpolate, offset by
        # $_offset. This moves the SINGLE existing `ports:` entry — see FRESH_PORT_VARS
        # for why an overlay must not be used (issue #343).
        #
        # Aux test overlays join the same treatment when their flag is passed: their
        # ports are offset here, their hard-coded container_names are re-pinned by
        # the generated overlay, and the files are recorded so stop/status/destroy
        # address the whole deployment (issue #347).
        local _port_vars=("${FRESH_PORT_VARS[@]}")
        local _aux_services=()
        local _aux_files=()
        if [ -n "$WITH_KEYCLOAK_TEST_FLAG" ]; then
            _port_vars+=("${FRESH_KEYCLOAK_PORT_VARS[@]}")
            _aux_files+=("$(overlay_file_for WITH_KEYCLOAK_TEST_FLAG)")
        fi
        if [ -n "$WITH_AUTHENTIK_TEST_FLAG" ]; then
            _port_vars+=("${FRESH_AUTHENTIK_PORT_VARS[@]}")
            _aux_files+=("$(overlay_file_for WITH_AUTHENTIK_TEST_FLAG)")
        fi
        if [ -n "$WITH_LDAP_TEST_FLAG" ]; then
            _port_vars+=("${FRESH_LDAP_PORT_VARS[@]}")
            _aux_services+=("${FRESH_LDAP_SERVICES[@]}")
            _aux_files+=("$(overlay_file_for WITH_LDAP_TEST_FLAG)" "deploy/compose/dev/docker-compose.ldap-test-trust.yml")
        fi
        if [ -n "$WITH_MOCK_LLM_FLAG" ]; then
            _port_vars+=("${FRESH_MOCK_LLM_PORT_VARS[@]}")
            _aux_services+=("${FRESH_MOCK_LLM_SERVICES[@]}")
            _aux_files+=("$(overlay_file_for WITH_MOCK_LLM_FLAG)")
        fi
        if [ -n "$WITH_MOCK_ASR_FLAG" ]; then
            _port_vars+=("${FRESH_MOCK_ASR_PORT_VARS[@]}")
            _aux_services+=("${FRESH_MOCK_ASR_SERVICES[@]}")
            _aux_files+=("$(overlay_file_for WITH_MOCK_ASR_FLAG)")
        fi
        if [ -n "$WITH_SMB_TEST_FLAG" ]; then
            _port_vars+=("${FRESH_SMB_PORT_VARS[@]}")
            _aux_services+=("${FRESH_SMB_SERVICES[@]}")
            _aux_files+=("$(overlay_file_for WITH_SMB_TEST_FLAG)")
        fi
        if [ -n "$WITH_MONITORING_FLAG" ]; then
            _port_vars+=("${FRESH_MONITORING_PORT_VARS[@]}")
            _aux_services+=("${FRESH_MONITORING_SERVICES[@]}")
            _aux_files+=("$(overlay_file_for WITH_MONITORING_FLAG)")
        fi
        if [ -n "$WITH_LLM_TEST_FLAG" ]; then
            _port_vars+=("${FRESH_LLM_TEST_PORT_VARS[@]}")
            _aux_services+=("${FRESH_LLM_TEST_SERVICES[@]}")
            _aux_files+=("$(overlay_file_for WITH_LLM_TEST_FLAG)")
        fi
        if [ -n "$WITH_EMBEDDINGS_FLAG" ]; then
            _port_vars+=("${FRESH_EMBEDDINGS_PORT_VARS[@]:?set by scripts/lib/embeddings-overlay.sh}")
            _aux_services+=("${FRESH_EMBEDDINGS_SERVICES[@]:?set by scripts/lib/embeddings-overlay.sh}")
            _aux_files+=("$(overlay_file_for WITH_EMBEDDINGS_FLAG)")
            _aux_files+=("${FRESH_EMBEDDINGS_GPU_OVERLAYS[@]:?set by scripts/lib/embeddings-overlay.sh}")
        fi
        # The engine is in the base file: every fresh deployment re-pins it and gets its own
        # secret, models directory and image tag.
        _aux_services+=("${FRESH_ENGINE_SERVICES[@]:?set by scripts/lib/engine-overlay.sh}")
        engine_fresh_pin "$FRESH_NAME"
        if [ -n "$WITH_ENGINE_SWEEP_FLAG" ]; then
            _aux_files+=("deploy/compose/dev/docker-compose.engine-operator.yml")
        fi
        if [ -n "$WITH_FAST_DIARIZATION_FLAG" ]; then
            _aux_files+=("deploy/compose/dev/docker-compose.engine-fast-diarization.yml")
        fi
        if [ -n "$WITH_PKI_FLAG" ]; then
            if [ "$ENVIRONMENT" = "dev" ]; then # prod's PKI overlay is recorded by fresh_prod_dispatch
                _port_vars+=("${FRESH_PKI_PORT_VARS[@]}")
                _aux_files+=("deploy/compose/dev/docker-compose.pki-dev.yml" "scripts/ops/pki/test-certs/pki-test.compose.yml")
            fi
        fi
        fresh_prod_dispatch
        fresh_apply_port_offset "$_offset" "${_port_vars[@]}"

        # Refuse to start when a port this stack needs is already bound. At offset 0
        # that is normally the main stack; at a non-zero offset it is a poorly chosen
        # offset. Exception: when THIS SAME fresh project holds them, proceed —
        # `compose up -d` just recreates changed services (e.g. after a .env edit).
        local _busy=""
        local _entry
        for _entry in "${FRESH_RESOLVED_PORTS[@]}"; do
            if fresh_port_in_use "${_entry#*:}"; then _busy="$_busy ${_entry#*:}"; fi
        done
        if [ -n "$_busy" ]; then
            local _holder
            _holder="$(docker ps --filter "label=com.docker.compose.project=${FRESH_PROJECT}" --format '{{.Names}}' 2>/dev/null | head -1)"
            if [ -n "$_holder" ]; then
                echo "ℹ️  Those ports are held by this same fresh deployment (${FRESH_PROJECT}) — re-upping in place."
            elif [ "$_offset" -eq 0 ]; then
                echo "❌ Cannot start fresh deployment on the standard ports — already bound:${_busy}"
                echo "   The main stack appears to be running. Either stop it, or run side-by-side:"
                echo "   ./opentr.sh start ${ENVIRONMENT} --fresh ${FRESH_NAME} --port-offset 100"
                exit 1
            else
                echo "❌ Cannot start fresh deployment '${FRESH_NAME}' with --port-offset ${_offset} — already bound:${_busy}"
                echo "   Something else holds those ports. Pick a different --port-offset."
                exit 1
            fi
        fi

        # The host-bind overlays are the one thing --fresh still cannot isolate:
        # they mount LIVE host directories, which a fresh stack would then share
        # with (and write into) alongside the main stack. Ports and container names
        # are not the problem here — the shared directory is.
        if [ -n "$WITH_WATCH_FLAG" ] || [ -n "$WITH_BACKUP_FLAG" ]; then
            echo "⚠️  --with-watch / --with-backup bind LIVE host directories (WATCH_HOST_PATH,"
            echo "   BACKUP_HOST_PATH, BACKUP_MIRROR_HOST_PATH) into the stack. Those paths are NOT"
            echo "   isolated by --fresh — this deployment will read and write the same host folders"
            echo "   as the main stack. Point them at a scratch dir before continuing if that matters."
        fi

        if [ -n "$DRY_RUN_FLAG" ]; then
            # A preview must not touch .fresh/: re-running `--fresh <name> --dry-run` against a
            # live deployment used to rewrite its recorded offset/aux files and its overlay.
            FRESH_OVERLAY="${FRESH_OVERLAY_DIR}/${FRESH_NAME}.yml"
            echo "🔎 DRY RUN — would write (nothing written):"
            echo "   ${FRESH_OVERLAY}  (container_name overlay)"
            if [ "$_offset" -ne 0 ]; then echo "   $(fresh_offset_file "$FRESH_NAME")  (offset ${_offset})"; fi
            if [ ${#_aux_files[@]} -gt 0 ]; then echo "   $(fresh_aux_file "$FRESH_NAME")  (${_aux_files[*]})"; fi
        else
            fresh_write_offset "$FRESH_NAME" "$_offset"
            fresh_write_aux "$FRESH_NAME" ${_aux_files[@]+"${_aux_files[@]}"}
            FRESH_OVERLAY="$(fresh_generate_overlay "$FRESH_NAME" "$_offset" ${_aux_services[@]+"${_aux_services[@]}"})"
        fi
        export COMPOSE_PROJECT_NAME="$FRESH_PROJECT"

        # --fresh isolates the compose PROJECT, named volumes, ports and container_names —
        # it does NOT touch the docker IMAGE TAG a build writes to, and deploy/compose/dev/docker-compose.dev.yml
        # hard-codes bare `opentranscribe-backend:latest` (and frontend/docs) for every dev service.
        # A build can happen here with NO --build flag: an unbuilt image (e.g. the engine's)
        # triggers one implicitly. Left unset, that build re-tags the SAME
        # `:latest` the MAIN dev stack's already-running containers resolved to — invisible until
        # its next restart-backend silently picks up this fresh deployment's code. Exporting
        # OT_DEV_IMAGE_TAG here (deploy/compose/dev/docker-compose.dev.yml interpolates
        # `${OT_DEV_IMAGE_TAG:-latest}`) makes a fresh build write `opentranscribe-backend:otfresh-<name>`
        # instead — force it unconditionally,
        # not merely `:-`, because an ambient OT_DEV_IMAGE_TAG left over from a previous fresh shell
        # session must not leak into THIS one.
        export OT_DEV_IMAGE_TAG="$FRESH_PROJECT"

        echo ""
        echo "🧪 FRESH DEPLOYMENT '${FRESH_NAME}': isolated project + volumes; NAS overlay IGNORED; real data untouched."
        echo "   Project: ${FRESH_PROJECT}  (containers: ${FRESH_PROJECT}-*)"
        if [ "$_offset" -ne 0 ]; then
            echo "   Port offset: +${_offset} (recorded in $(fresh_offset_file "$FRESH_NAME"))"
        else
            echo "   Port offset: none — standard ports"
        fi
        echo "   Published ports:$(fresh_port_summary)"
        echo ""

        # Force NAS off in fresh mode regardless of .env.
        NO_NAS_FLAG="--no-nas"
        NAS_FLAG=""

        if [ -n "$NO_BINDMOUNT_FLAG" ]; then
            echo "🖼️  --no-bindmount: this deployment will run the BUILT IMAGE, not live"
            echo "   ./backend edits — a code change needs '--build' + a fresh 'up', not a save."
            echo ""
        fi
    else
        if [ -n "$PORT_OFFSET" ]; then
            echo "⚠️  --port-offset is only honored in fresh mode (--fresh); ignoring."
        fi
        if [ -n "$NO_BINDMOUNT_FLAG" ]; then
            echo "⚠️  --no-bindmount is only honored in fresh mode (--fresh); ignoring."
        fi

        # Mirror image: the --fresh branch above unconditionally pins OT_DEV_IMAGE_TAG to
        # this deployment's own project. This non-fresh branch must be equally
        # unconditional in the OTHER direction — reset it to "latest" rather than leaving
        # it unset, or an OT_DEV_IMAGE_TAG left exported in the invoking shell (a prior
        # `--fresh` session, a CI job, a wrapper script) would silently carry over and
        # make a plain `start dev` build/run the SHARED opentranscribe-backend against a
        # stale fresh tag instead of :latest — the same cross-contamination this file
        # exists to prevent, just mirrored.
        export OT_DEV_IMAGE_TAG="latest"
    fi

    if [ -n "$GPU_SCALE_FLAG" ]; then
        export COMPOSE_PROFILES="gpu-scale"
    fi

    echo "🚀 Starting OpenTranscribe in ${ENVIRONMENT} mode..."

    if [ -n "$GPU_DEVICE_OVERRIDE" ]; then
        apply_gpu_device_override "$GPU_DEVICE_OVERRIDE"
        warn_gpu_device_override_conflicts "$GPU_DEVICE_OVERRIDE"
    fi

    apply_gpu_scale_default_worker_override "${GPU_SCALE_DEFAULT_WORKER_OVERRIDE-}" "$GPU_SCALE_FLAG"
    warn_ignored_gpu_device_exports

    if [ -n "$GPU_SCALE_FLAG" ]; then
        echo "🎯 Multi-GPU scaling enabled"
    fi

    if [ -n "$LITE_FLAG" ]; then
        echo "☁️  Lite mode enabled (cloud-only ASR, no GPU required)"
    fi

    # Ensure Docker is running
    check_docker

    apply_compute_mode "$CPU_FLAG" "$LITE_FLAG"

    # Set build environment
    export BUILD_ENV="$ENVIRONMENT"

    # Side-effecting host preparation. Skipped under --dry-run so the compose chain
    # can be resolved and validated cheaply (scripts/guards/validate-deployments.sh runs this
    # ~20 times). The model-cache steps in particular will `docker pull` a multi-GB
    # backend image when the cache is cold, which a validation loop must never do.
    # detect_and_configure_hardware above is deliberately NOT skipped: it is read-only
    # and exports DOCKER_RUNTIME, which add_gpu_overlay() below uses to decide whether
    # deploy/compose/docker-compose.gpu.yml gets added to COMPOSE_FILES —
    # skipping it would validate a different overlay set than we run.
    if [ -z "$DRY_RUN_FLAG" ]; then
        # See require_env_file_or_die's own comment: a real (non-dry) start is
        # exactly the case where a missing .env stops interpolating anything
        # useful and the first symptom shows up in Postgres, not here.
        require_env_file_or_die

        # Create necessary directories
        create_required_dirs

        # Fix model cache permissions for non-root container
        fix_model_cache_permissions

        # Generate a real MinIO KMS secret key if .env still has .env.example's
        # shipped placeholder, so a genuinely fresh `cp .env.example .env` boots
        # MinIO's KMS auto-encryption without manual intervention (issue #614).
        ensure_minio_kms_secret ".env" || exit 1
        # Unconditional owner-only lock (issue #857) -- not reachable via
        # ensure_minio_kms_secret alone once a real key is already in place.
        ensure_env_permissions ".env"
    fi

    # Compose file list and `up` build flags from where the images come from (image-source.sh).
    image_source_select "Starting services"

    # Add GPU overlay if NVIDIA GPU is detected and Container Toolkit is available
    add_gpu_overlay

    # --gpu-scale: one engine per listed card and the queue workers that feed them
    engine_scale_configure

    # Add NAS/NVMe storage overlay if requested via --nas flag
    # or auto-detect when storage path env vars are set.
    #
    # --no-nas (and fresh mode, which forces it) suppresses both the explicit and
    # the auto-detect path so the live bind-mounted data is never attached.
    if [ -n "$NO_NAS_FLAG" ]; then
        if [ -n "$FRESH_FLAG" ]; then
            : # banner already printed by fresh mode
        elif [ -n "$MINIO_NAS_PATH" ] || [ -n "$POSTGRES_DATA_PATH" ] || [ -n "$OPENSEARCH_DATA_PATH" ]; then
            echo "🚫 --no-nas: NAS overlay suppressed (using Docker named volumes; live bind data untouched)"
        fi
        NAS_FLAG=""
    elif [ -z "$NAS_FLAG" ] && { [ -n "$MINIO_NAS_PATH" ] || [ -n "$POSTGRES_DATA_PATH" ] || [ -n "$OPENSEARCH_DATA_PATH" ]; }; then
        NAS_FLAG="--nas"
        echo "💾 NAS overlay AUTO-LOADED from .env (storage at MinIO=${MINIO_NAS_PATH:-default}, PG=${POSTGRES_DATA_PATH:-default}, OS=${OPENSEARCH_DATA_PATH:-default}). Use --no-nas to skip."
    fi
    # The overlays start and reset share, in chain order (scripts/cli/opentr-overlays.sh).
    add_shared_stack_overlays

    # Add LDAP test container (LDAPS + trusted CA) if requested
    add_flag_overlay WITH_LDAP_TEST_FLAG
    add_ldap_test_trust_overlay

    # Add Keycloak test container if requested
    if [ -n "$WITH_KEYCLOAK_TEST_FLAG" ]; then
        if [ -f "deploy/compose/dev/docker-compose.keycloak.yml" ]; then
            COMPOSE_FILES="$COMPOSE_FILES -f deploy/compose/dev/docker-compose.keycloak.yml"
            echo "🔐 Adding Keycloak test container (deploy/compose/dev/docker-compose.keycloak.yml)"
            echo "   Keycloak URL: http://localhost:${KEYCLOAK_PORT:-8180}"
            echo "   Admin credentials: admin / admin"
        else
            echo "⚠️  --with-keycloak-test specified but deploy/compose/dev/docker-compose.keycloak.yml not found"
        fi
    fi

    # Add Authentik test container if requested
    if [ -n "$WITH_AUTHENTIK_TEST_FLAG" ]; then
        if [ -f "deploy/compose/dev/docker-compose.authentik.yml" ]; then
            COMPOSE_FILES="$COMPOSE_FILES -f deploy/compose/dev/docker-compose.authentik.yml"
            echo "🔐 Adding Authentik test container (deploy/compose/dev/docker-compose.authentik.yml)"
            echo "   Authentik URL: http://localhost:${AUTHENTIK_PORT:-9022}"
            if [ -n "${AUTHENTIK_BOOTSTRAP_PASSWORD:-}" ]; then
                echo "   Bootstrap credentials: ${AUTHENTIK_BOOTSTRAP_EMAIL:-admin@example.com} / (AUTHENTIK_BOOTSTRAP_PASSWORD from your environment)"
            else
                echo "   Bootstrap credentials: ${AUTHENTIK_BOOTSTRAP_EMAIL:-admin@example.com} / admin_password"
            fi
        else
            echo "⚠️  --with-authentik-test specified but deploy/compose/dev/docker-compose.authentik.yml not found"
        fi
    fi

    # Add Watch Sources overlay if requested (mounts the host watch folder)
    if [ -n "$WITH_WATCH_FLAG" ]; then
        if [ -f "deploy/compose/docker-compose.watch.yml" ]; then
            WATCH_HOST_PATH="${WATCH_HOST_PATH:-./watch}"
            [ -n "$DRY_RUN_FLAG" ] || mkdir -p "$WATCH_HOST_PATH"
            # Match the non-root container user so imports can read/write. appuser is
            # uid 1000 / gid 999 (see CONTAINER_UID_GID in scripts/lib/common.sh) — the owner
            # bit is what the import path needs, but keep the GID honest.
            [ -n "$DRY_RUN_FLAG" ] || chown_watch_folder "$WATCH_HOST_PATH"
            export WATCH_HOST_PATH
            COMPOSE_FILES="$COMPOSE_FILES -f deploy/compose/docker-compose.watch.yml"
            echo "👁️  Adding Watch Sources overlay (deploy/compose/docker-compose.watch.yml)"
            echo "   Host watch folder: $WATCH_HOST_PATH → /watch (in containers)"
        else
            echo "⚠️  --with-watch specified but deploy/compose/docker-compose.watch.yml not found"
        fi
    fi

    # Add SMB test container if requested (Samba share for watch-source testing)
    if [ -n "$WITH_SMB_TEST_FLAG" ]; then
        if [ -f "deploy/compose/dev/docker-compose.smb-test.yml" ]; then
            COMPOSE_FILES="$COMPOSE_FILES -f deploy/compose/dev/docker-compose.smb-test.yml"
            echo "🗄️  Adding SMB test container (deploy/compose/dev/docker-compose.smb-test.yml)"
            echo "   SMB share: smb://localhost:${SMB_TEST_PORT:-4450}/media  (testuser / testpass)"
        else
            echo "⚠️  --with-smb-test specified but deploy/compose/dev/docker-compose.smb-test.yml not found"
        fi
    fi

    # Add Monitoring overlay if requested (Prometheus + Grafana for the /metrics endpoint)
    if [ -n "$WITH_MONITORING_FLAG" ]; then
        if [ -f "deploy/compose/services/docker-compose.monitoring.yml" ]; then
            COMPOSE_FILES="$COMPOSE_FILES -f deploy/compose/services/docker-compose.monitoring.yml"
            overlay_banner monitoring
        else
            echo "⚠️  --with-monitoring specified but deploy/compose/services/docker-compose.monitoring.yml not found"
        fi
    fi

    # Add Backup overlay if requested (mounts BACKUP_HOST_PATH for scheduled backups
    # and BACKUP_MIRROR_HOST_PATH for the incremental media mirror, issue #242)
    if [ -n "$WITH_BACKUP_FLAG" ]; then
        if [ -f "deploy/compose/docker-compose.backup.yml" ]; then
            BACKUP_HOST_PATH="${BACKUP_HOST_PATH:-./backups}"
            BACKUP_MIRROR_HOST_PATH="${BACKUP_MIRROR_HOST_PATH:-./media-mirror}"
            if [ -z "$DRY_RUN_FLAG" ]; then
                mkdir -p "$BACKUP_HOST_PATH" 2>/dev/null || true
                mkdir -p "$BACKUP_MIRROR_HOST_PATH" 2>/dev/null || true
            fi
            export BACKUP_HOST_PATH BACKUP_MIRROR_HOST_PATH
            COMPOSE_FILES="$COMPOSE_FILES -f deploy/compose/docker-compose.backup.yml"
            echo "💾 Adding Backup overlay (deploy/compose/docker-compose.backup.yml)"
            echo "   Backup destination: $BACKUP_HOST_PATH → /backups (configure in admin UI → Backups)"
            echo "   Media mirror:       $BACKUP_MIRROR_HOST_PATH → /media-mirror (admin UI → Backups → Media Mirror)"
        else
            echo "⚠️  --with-backup specified but deploy/compose/docker-compose.backup.yml not found"
        fi
    fi

    # Fresh-mode overlay goes LAST so its container_name re-pinning wins. Ports are
    # NOT overlaid — they come from the exported *_PORT vars (see FRESH_PORT_VARS).
    if [ -n "$FRESH_FLAG" ] && [ -n "$FRESH_OVERLAY" ]; then
        COMPOSE_FILES="$COMPOSE_FILES -f $FRESH_OVERLAY$(fresh_synonyms_chain "$FRESH_NAME")"
    fi

    # --no-bindmount: replace the ./backend:/app hot-reload bind (and drop
    # --reload) on every service it's mounted into, so the fresh stack runs the
    # built image instead of whatever is on disk (issue #55). Generated from
    # `docker compose config` over the EXACT chain assembled above (GPU + aux
    # overlays + the fresh container_name overlay all included), then appended
    # last so its !override sees — and replaces — the fully-merged volume list.
    if [ -n "$FRESH_FLAG" ] && [ -n "$NO_BINDMOUNT_FLAG" ]; then
        if [ -n "$DRY_RUN_FLAG" ]; then
            FRESH_BAKED_OVERLAY="${FRESH_OVERLAY_DIR}/${FRESH_NAME}-baked.yml" # not generated in a preview
        else
            FRESH_BAKED_OVERLAY="$(fresh_generate_baked_overlay "$FRESH_NAME" "$COMPOSE_FILES")"
        fi
        COMPOSE_FILES="$COMPOSE_FILES -f $FRESH_BAKED_OVERLAY"
    fi

    # --no-bindmount means "the IMAGE is the code", so it MUST force a recreate.
    #
    # Compose keys recreation on the SERVICE CONFIG, and `opentranscribe-backend:latest`
    # is the same *name* even when the tag points at a different image — so `up -d --build`
    # rebuilt the image and left the old containers running. Measured: the measurement stack
    # served a two-hour-old image (866eace4) while the tag had moved to 9bfae667, and
    # `printenv GIT_SHA` inside the container disagreed with the SHA baked into that image.
    # "Rebuild + redeploy" deployed nothing, silently, and every measurement taken against
    # it described code nobody was running.
    #
    # Fatal for a BAKED stack specifically: with the bind mount gone there is no other route
    # for new code to reach the container. Bind-mounted dev is unaffected (the source is
    # live), which is why this is scoped to the flag instead of applied to every start.
    #
    # Computed BEFORE the dry-run block on purpose — a preview that omits a flag the real
    # run passes is the same class of defect as the bug above.
    #
    # ⚠️ MEASURED 2026-08-20: THIS IS NOT SUFFICIENT ON ITS OWN. `bash -x` confirms the flag
    # reaches the wire — `up -d --wait --wait-timeout 700 --build --force-recreate` — and
    # compose still reported 0 "Recreated" lines and left containers at their previous
    # creation timestamp. So `--force-recreate` is necessary but not honoured here, and the
    # cause is in compose rather than in this script (issue #75, still open).
    #
    # Until that is understood, VERIFY after any rebuild that is going to be measured:
    #     docker exec <proj>-backend printenv GIT_SHA
    #     docker run --rm --entrypoint printenv opentranscribe-backend:latest GIT_SHA
    # and if they disagree, recreate surgically (this DOES work):
    #     COMPOSE_PROJECT_NAME=<proj> <the *_PORT vars for the offset> \
    #     docker compose <the same -f chain> up -d --no-deps --force-recreate \
    #       backend celery-worker celery-embedding-worker
    RECREATE_CMD=""
    if [[ -n "$NO_BINDMOUNT_FLAG" ]]; then
        RECREATE_CMD="--force-recreate"
    fi

    image_source_prepare "$COMPOSE_FILES"

    # Dry-run: print exactly what WOULD run and exit without touching Docker.
    if [ -n "$DRY_RUN_FLAG" ]; then
        echo ""
        echo "🔎 DRY RUN — no containers started."
        echo "   COMPOSE_PROJECT_NAME: ${COMPOSE_PROJECT_NAME:-opentranscribe (default)}"
        echo "   OT_DEV_IMAGE_TAG: ${OT_DEV_IMAGE_TAG:-latest} (fresh and non-fresh both set this explicitly)"
        echo "   Compose files:"
        for _f in $COMPOSE_FILES; do
            [ "$_f" = "-f" ] && continue
            echo "     - $_f"
        done
        # The values compose will interpolate into `device_ids:`. Printed always (not
        # only under --gpu-device) so a dry run answers "which card does this stack
        # actually take?" without reading .env and five overlay files.
        echo "   GPU device reservations (as compose will interpolate them):"
        echo "     $(gpu_device_reservations) LLM_TEST_GPU_DEVICE_ID=${LLM_TEST_GPU_DEVICE_ID:-2}"
        echo "   Command that WOULD run:"
        echo "     docker compose $COMPOSE_FILES up -d ${BUILD_CMD:-} $RECREATE_CMD"
        [ -n "$FRESH_FLAG" ] && echo "   (fresh mode: NAS overlay omitted by design; real data untouched)"
        [ -n "$SEED_BENCHMARK_FLAG" ] && echo "   (would seed benchmark media via scripts/dev/seed-fresh-deployment.sh after healthy)"
        return 0
    fi

    # Best-effort live-data guardrail markers (only when the NAS overlay is active
    # and we are NOT in fresh mode — fresh uses named volumes, no bind dirs).
    if [ -n "$NAS_FLAG" ] && [ -z "$FRESH_FLAG" ]; then
        write_live_data_markers
    fi

    # Refuse to start when a host port we are about to publish is already taken by
    # something that is not us (issue #553). The fresh path has had this since #347;
    # without it here, a collision makes `compose up` abort PART WAY THROUGH and
    # strand every service it had not reached in `Created`. Skipped in fresh mode,
    # which ran its own offset-aware check earlier.
    if [ -z "$FRESH_FLAG" ]; then
        _pf_ports=("${FRESH_PORT_VARS[@]}")
        [ -n "$WITH_LDAP_TEST_FLAG" ] && _pf_ports+=("${FRESH_LDAP_PORT_VARS[@]}")
        [ -n "$WITH_MOCK_LLM_FLAG" ] && _pf_ports+=("${FRESH_MOCK_LLM_PORT_VARS[@]}")
        [ -n "$WITH_MOCK_ASR_FLAG" ] && _pf_ports+=("${FRESH_MOCK_ASR_PORT_VARS[@]}")
        [ -n "$WITH_SMB_TEST_FLAG" ] && _pf_ports+=("${FRESH_SMB_PORT_VARS[@]}")
        [ -n "$WITH_MONITORING_FLAG" ] && _pf_ports+=("${FRESH_MONITORING_PORT_VARS[@]}")
        [ -n "$WITH_LLM_TEST_FLAG" ] && _pf_ports+=("${FRESH_LLM_TEST_PORT_VARS[@]}")
        # Slot-selected, so only the ports of the slots this run starts (embeddings_enabled_port_entries).
        [ -n "$WITH_EMBEDDINGS_FLAG" ] && mapfile -t -O "${#_pf_ports[@]}" _pf_ports < <(embeddings_enabled_port_entries)
        # Keycloak (issue #630): this list previously covered every aux test overlay except
        # keycloak-test/authentik-test, so a bound 8180 failed deep inside `compose up --wait`
        # instead of failing fast here. Only Keycloak is added — Authentik is out of scope
        # (scripts/test/run-dev-tests.sh's overlay table deliberately excludes it; see that file).
        [ -n "$WITH_KEYCLOAK_TEST_FLAG" ] && _pf_ports+=("${FRESH_KEYCLOAK_PORT_VARS[@]}")
        # Drop ports whose service is profile-gated and not being started -- see
        # OT_PROFILE_GATED_PORT_VARS. Checking them refuses the run over a port nothing in
        # this invocation will bind.
        _pf_checked=()
        for _pf_entry in "${_pf_ports[@]}"; do
            _pf_gated=""
            for _pf_gated_var in "${OT_PROFILE_GATED_PORT_VARS[@]}"; do
                [ "${_pf_entry%%=*}" = "$_pf_gated_var" ] && _pf_gated="yes" && break
            done
            [ -n "$_pf_gated" ] || _pf_checked+=("$_pf_entry")
        done
        preflight_ports_or_die "${_pf_checked[@]}"
    fi

    # Start services with appropriate compose files.
    # --wait blocks until every service is healthy (or the timeout elapses) so a
    # "created-but-never-started" container surfaces as a non-zero exit instead of
    # a silent failure. NOTE --wait does NOT cover a port-bind failure: that aborts
    # before any health check runs, which is what preflight_ports_or_die above is
    # for. --wait-timeout 700 covers the backend's 600s start_period.
    local -a compose_args build_args recreate_args
    read -r -a compose_args <<<"$COMPOSE_FILES"
    read -r -a build_args <<<"${BUILD_CMD:-}"
    read -r -a recreate_args <<<"$RECREATE_CMD"
    if ! docker compose "${compose_args[@]}" up -d --wait --wait-timeout 700 "${build_args[@]}" "${recreate_args[@]}"; then
        echo ""
        echo "❌ Startup failed — one or more services did not become healthy."
        echo "📊 Service status:"
        docker compose "${compose_args[@]}" ps
        echo ""
        echo "📋 Recent logs:"
        docker compose "${compose_args[@]}" logs --tail=50
        exit 1
    fi

    # `up --wait` returning 0 is not proof by itself — see verify_stack_health's
    # header comment for the race this closes (issue #962).
    if ! verify_stack_health "$COMPOSE_FILES"; then
        exit 1
    fi
    ot_remove_finished_oneshots "$COMPOSE_FILES" "logs/${COMPOSE_PROJECT_NAME:-opentranscribe}"

    # Fix pipeline_scratch volume permissions (created by compose above) —
    # the volume is root-owned by default, which breaks the shared-memory
    # handoff between CPU preprocess and GPU/embedding workers.
    fix_volume_permissions

    # Baked stack: prove the containers run the code this invocation built
    # (issue #528) — compose has served a stale image here despite --force-recreate.
    if [ -n "$NO_BINDMOUNT_FLAG" ] && [ -n "$FRESH_FLAG" ]; then
        fresh_verify_baked_git_sha "$COMPOSE_FILES"
    fi

    # Display container status
    echo "📊 Container status:"
    docker compose "${compose_args[@]}" ps

    # Print access information
    echo "✅ Services are up and healthy."
    print_access_info

    # Display log commands
    echo "📋 To view logs, run:"
    echo "- All logs: docker compose logs -f"
    echo "- Backend logs: docker compose logs -f backend"
    echo "- Frontend logs: docker compose logs -f frontend"
    if [ -n "$GPU_SCALE_FLAG" ]; then
        echo "- Engines and their queue workers: docker compose logs -f ot-engine ot-engine-b celery-worker-gpu-scaled"
    elif [ -n "$LITE_FLAG" ]; then
        echo "- Cloud ASR worker logs: docker compose logs -f celery-cloud-asr-worker"
    else
        echo "- Celery worker logs: docker compose logs -f celery-worker"
    fi
    echo "- Celery beat logs: docker compose logs -f celery-beat"

    # Print help information
    print_help_commands

    # Seed benchmark media into a fresh deployment once it is healthy.
    if [ -n "$SEED_BENCHMARK_FLAG" ]; then
        if [ -z "$FRESH_FLAG" ]; then
            echo "⚠️  --seed-benchmark is only honored in fresh mode (--fresh); skipping."
        elif [ -f "scripts/dev/seed-fresh-deployment.sh" ]; then
            # BACKEND_PORT was exported with the offset already applied.
            local _seed_backend_port="${BACKEND_PORT:-5174}"
            echo ""
            echo "🌱 Seeding benchmark media into fresh deployment '${FRESH_NAME}' (backend :${_seed_backend_port})..."
            BACKEND_URL="http://localhost:${_seed_backend_port}" \
                bash scripts/dev/seed-fresh-deployment.sh || echo "⚠️  Seeding did not complete (non-fatal)."
        else
            echo "⚠️  --seed-benchmark requested but scripts/dev/seed-fresh-deployment.sh not found."
        fi
    fi
}
