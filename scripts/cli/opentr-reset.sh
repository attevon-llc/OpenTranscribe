#!/usr/bin/env bash
# opentr.sh reset: delete the stack's data and start it again.
# Sourced by opentr.sh, never run on its own.

# Function to reset and initialize the environment
reset_and_init() {
    ENVIRONMENT=${1:-dev}
    shift || true # Remove first argument

    parse_stack_options reset "$@"
    image_source_init reset

    if [ -n "$GPU_SCALE_FLAG" ]; then
        export COMPOSE_PROFILES="gpu-scale"
    fi

    echo "🔄 Running reset and initialize for OpenTranscribe in ${ENVIRONMENT} mode..."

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

    # Compose file list and `up` build flags from where the images come from (image-source.sh).
    image_source_select "Resetting"

    # Add GPU overlay if NVIDIA GPU is detected and Container Toolkit is available
    add_gpu_overlay

    # --gpu-scale: one engine per listed card and the queue workers that feed them
    engine_scale_configure

    # Add NAS/NVMe storage overlay if requested via --nas flag
    # or auto-detect when storage path env vars are set.
    # --no-nas suppresses both the explicit and the auto-detect path so the live
    # bind-mounted data is never attached (and never wiped by the reset's down -v).
    if [ -n "$NO_NAS_FLAG" ]; then
        if [ -n "$MINIO_NAS_PATH" ] || [ -n "$POSTGRES_DATA_PATH" ] || [ -n "$OPENSEARCH_DATA_PATH" ]; then
            echo "🚫 --no-nas: NAS overlay suppressed (using Docker named volumes; live bind data untouched)"
        fi
        NAS_FLAG=""
    elif [ -z "$NAS_FLAG" ] && { [ -n "$MINIO_NAS_PATH" ] || [ -n "$POSTGRES_DATA_PATH" ] || [ -n "$OPENSEARCH_DATA_PATH" ]; }; then
        NAS_FLAG="--nas"
        echo "ℹ️  Auto-detected custom storage paths in .env, enabling NAS overlay"
    fi
    # The overlays start and reset share, in chain order (scripts/cli/opentr-overlays.sh).
    add_shared_stack_overlays

    add_flag_overlay WITH_LDAP_TEST_FLAG
    add_ldap_test_trust_overlay

    add_flag_overlay WITH_KEYCLOAK_TEST_FLAG

    add_flag_overlay WITH_AUTHENTIK_TEST_FLAG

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

    add_flag_overlay WITH_SMB_TEST_FLAG

    add_flag_overlay WITH_MONITORING_FLAG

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

    # The footprint's overlay follows every other overlay; a refused combination stops here.
    opentr_footprint_chain || exit 2

    # Dry-run: print exactly what WOULD run and exit before touching Docker — most
    # important here of anywhere in this script, since the next step is `down -v`,
    # which destroys the current stack's data. A --dry-run that silently proceeded
    # to a real reset would be the opposite of what it promises.
    if [ -n "$DRY_RUN_FLAG" ]; then
        echo ""
        echo "🔎 DRY RUN — no containers stopped, no volumes removed."
        echo "   COMPOSE_PROJECT_NAME: ${COMPOSE_PROJECT_NAME:-opentranscribe (default)}"
        echo "   Compose files:"
        for _f in $COMPOSE_FILES; do
            [ "$_f" = "-f" ] && continue
            echo "     - $_f"
        done
        echo "   Would run: docker compose \$COMPOSE_FILES down -v"
        echo "   ...then rebuild and start all services (--build)."
        return 0
    fi

    # Everything that can fail runs BEFORE `down -v`: a failed precondition must leave the
    # current stack and its data untouched, not abort halfway with the volumes already gone.
    # Create necessary directories
    create_required_dirs

    # Fix model cache permissions for non-root container
    fix_model_cache_permissions

    # Generate a real MinIO KMS secret key if .env still has .env.example's
    # shipped placeholder (issue #614).
    ensure_minio_kms_secret ".env" || exit 1
    # Unconditional owner-only lock (issue #857) -- not reachable via
    # ensure_minio_kms_secret alone once a real key is already in place.
    ensure_env_permissions ".env"

    echo "🛑 Stopping all containers and removing volumes..."
    # Drain CUDA-holding workers before the destructive `down -v` below (issue #782).
    ot_drain_gpu_workers "$COMPOSE_FILES"
    local -a compose_args build_args
    read -r -a compose_args <<<"$COMPOSE_FILES"
    read -r -a build_args <<<"${BUILD_CMD:-}"
    docker compose "${compose_args[@]}" down -v

    # Start all services - docker compose handles dependency ordering via depends_on.
    # --wait blocks until healthy (or timeout) so a failed startup is a non-zero
    # exit, not a silent "created but not running". --wait-timeout 700 covers the
    # backend's 600s start_period.
    echo "🚀 Starting all services..."
    if ! docker compose "${compose_args[@]}" up -d --wait --wait-timeout 700 "${build_args[@]}"; then
        echo ""
        echo "❌ Startup failed — one or more services did not become healthy."
        echo "📊 Service status:"
        docker compose "${compose_args[@]}" ps
        echo ""
        echo "📋 Recent logs:"
        docker compose "${compose_args[@]}" logs --tail=50
        exit 1
    fi

    # Fix pipeline_scratch volume permissions (recreated after reset).
    fix_volume_permissions

    # `up --wait` already waited for every healthcheck, the backend's included; verify_stack_health
    # closes its known race (issue #962), the same check `start` makes. No poll.
    verify_stack_health "$COMPOSE_FILES" || exit 1
    ot_remove_finished_oneshots "$COMPOSE_FILES" "logs/${COMPOSE_PROJECT_NAME:-opentranscribe}"

    # Note: Database tables, admin user, default tags, and system prompts are
    # automatically created by Alembic migrations and initial_data.py on backend startup
    # (runs on first container start when postgres_data volume is empty after 'down -v')

    echo "✅ Setup complete!"

    # Print access information
    print_access_info
}
