#!/usr/bin/env bash
# GPU detection and the compute-mode choice for opentr.sh start/reset, and the GPU and NAS storage
# overlays that follow from them.
# Sourced by opentr.sh, never run on its own.

# Does the Docker daemon expose the NVIDIA container runtime?
#
#   0 = yes · 1 = checked, and no · 2 = COULD NOT CHECK (daemon gave nothing usable)
#
# The 1-vs-2 split is this repo's standing convention for "checked and negative"
# versus "no evidence either way" (security-scan.sh's 1-vs-2,
# scripts/lib/manifest_platform_check.py's 1-vs-3), and it earns its keep here: the
# caller degrades the ENTIRE stack to CPU on a negative, so "the daemon did not
# answer" must not be reported as "this host has no GPU support".
#
# ⚠️ NEVER WRITE THIS AS `docker info | grep -q nvidia`. That is exactly what it was,
# and under this script's `set -o pipefail` it SILENTLY INVERTS: `grep -q` exits at
# its first match while `docker info` is still writing, `docker info` then dies with
# SIGPIPE (141), and pipefail makes the pipeline's status 141 — so a MATCH is read as
# a NON-match. It is a race, so it is intermittent and looks like anything but a bug
# in this line. Measured on this host, idle: `rc=141` once per 200-600 invocations;
# the gate starts a stack right after a teardown, when the daemon is busiest.
#
# What it cost on 2026-09-07 (`/tmp/ot-run-dev-tests.ahnET0/overlay-bringup.log`):
# `./opentr.sh start dev` printed "NVIDIA GPU detected but Container Toolkit not
# available", dropped BOTH deploy/compose/docker-compose.gpu.yml and the sidecar's GPU file
# from the chain, and the whole dev stack — celery-worker included — came up with
# `HostConfig.DeviceRequests: null`. The sidecar served ~68 real /diarize requests with
# `device="cpu"` and nothing surfaced it, which is precisely the silent degradation
# a CPU-safe base plus a separate GPU file is meant to make visible.
#
# Capturing into a variable first means there is no pipe left to break; the retry
# covers a genuinely busy daemon. `case` rather than `[[ == * ]]` so the test stays
# readable next to the `return` codes.
#
# ⚠️ THERE IS A SECOND COPY OF THIS FUNCTION, IN setup-opentranscribe.sh, AND THE TWO
# MUST MOVE TOGETHER. That script is fetched and run standalone (`curl -fsSL … | bash`),
# so it can have no sourcing dependency on this repo and the duplication is deliberate.
# Its copy is the more severe of the two: it PERSISTS its verdict into the user's .env
# and never re-detects, so one inverted probe pins a real GPU host to CPU permanently.
#
# Guarded by backend/tests/unit/test_opentr_docker_probe_sigpipe.py.
docker_runtime_has_nvidia() {
    local info="" rc=0 attempt=0
    for attempt in 1 2 3; do
        info="$(docker info 2>/dev/null)"
        rc=$?
        if [ "$rc" -eq 0 ] && [ -n "$info" ]; then
            break
        fi
        if [ "$attempt" -lt 3 ]; then
            sleep 1
        fi
    done

    if [ "$rc" -ne 0 ] || [ -z "$info" ]; then
        return 2
    fi

    case "$info" in
        *nvidia*) return 0 ;;
        *) return 1 ;;
    esac
}

# Function to detect and configure hardware
detect_and_configure_hardware() {
    echo "🔍 Detecting hardware configuration..."

    # Detect platform
    PLATFORM=$(uname -s | tr '[:upper:]' '[:lower:]')
    ARCH=$(uname -m)

    # Initialize default values
    export USE_GPU="auto"
    export DOCKER_RUNTIME=""
    export BACKEND_DOCKERFILE="Dockerfile.prod"
    export BUILD_ENV="development"

    # FORCE_CPU_MODE=true in .env is an explicit opt-out of GPU usage even on a GPU host —
    # opentranscribe.sh has honoured this since it was added; opentr.sh silently ignored it,
    # so `./opentr.sh start dev` loaded the nvidia GPU reservation (and the engine GPU
    # overlay, gated on the same $DOCKER_RUNTIME below) anyway. `--cpu`/`--lite` already clear
    # DOCKER_RUNTIME themselves; this only covers the .env-only opt-out those flags don't set.
    if [ "$(printf '%s' "${FORCE_CPU_MODE:-}" | tr -d '[:space:]' | tr '[:upper:]' '[:lower:]')" = "true" ]; then
        echo "🧮 CPU-only mode (FORCE_CPU_MODE=true in .env) — skipping GPU detection"
        export USE_GPU="false"
        export DOCKER_RUNTIME=""
        export BACKEND_DOCKERFILE="Dockerfile.prod"
        export BUILD_ENV="development"
        TARGETPLATFORM="linux/$([[ "$ARCH" == "arm64" ]] && echo "arm64" || echo "amd64")"
        export TARGETPLATFORM
        echo "📋 Hardware Configuration:"
        echo "  Platform: $PLATFORM"
        echo "  Architecture: $ARCH"
        echo "  Docker Runtime: default"
        return
    fi

    # Check for NVIDIA GPU
    if command -v nvidia-smi &>/dev/null && nvidia-smi &>/dev/null; then
        echo "✅ NVIDIA GPU detected"
        export DOCKER_RUNTIME="nvidia"
        export USE_GPU="true"

        # Check for NVIDIA Container Toolkit. See docker_runtime_has_nvidia's header for
        # why this is a function call and not `docker info | grep -q nvidia`.
        local toolkit_rc=0
        docker_runtime_has_nvidia
        toolkit_rc=$?
        if [ "$toolkit_rc" -eq 0 ]; then
            echo "✅ NVIDIA Container Toolkit available"
        else
            # "could not check" and "checked, no toolkit" are DIFFERENT outcomes and must
            # read differently — collapsing them is what made a transient daemon hiccup
            # indistinguishable from a CPU-only host for as long as it took to notice.
            if [ "$toolkit_rc" -eq 2 ]; then
                echo "⚠️  COULD NOT DETERMINE whether the NVIDIA Container Toolkit is available"
                echo "   (\`docker info\` returned nothing usable after 3 attempts — busy daemon?)"
            else
                echo "⚠️  NVIDIA GPU detected but Container Toolkit not available"
            fi
            echo "   Falling back to CPU mode: NO GPU overlay will be loaded, so celery-worker"
            echo "   and the engine will run on CPU (much slower)."
            echo "   On a GPU host, re-run this command once \`docker info\` reports the nvidia runtime."
            export DOCKER_RUNTIME=""
            export USE_GPU="false"
        fi
    elif [[ "$PLATFORM" == "darwin" && "$ARCH" == "arm64" ]]; then
        echo "✅ Apple Silicon detected"
        export USE_GPU="false"
    else
        echo "ℹ️  Using CPU processing"
        export USE_GPU="false"
    fi

    # Set additional environment variables
    TARGETPLATFORM="linux/$([[ "$ARCH" == "arm64" ]] && echo "arm64" || echo "amd64")"
    export TARGETPLATFORM

    echo "📋 Hardware Configuration:"
    echo "  Platform: $PLATFORM"
    echo "  Architecture: $ARCH"
    echo "  Docker Runtime: ${DOCKER_RUNTIME:-default}"
}

# Picks the compute target for start/reset. --cpu and --lite never probe the GPU: they pin
# CPU-safe defaults, so the GPU overlay is not added. Anything else is detected from the host.
apply_compute_mode() {
    local cpu_requested="$1"
    local lite_requested="$2"
    local reason

    if [ -n "$cpu_requested" ]; then
        echo "🧮 CPU-only mode enabled: transcription runs locally on the CPU and the GPU overlay is not loaded"
        reason="--cpu requested"
    elif [ -n "$lite_requested" ]; then
        reason="lite mode uses cloud ASR providers"
    else
        detect_and_configure_hardware
        return
    fi

    echo "ℹ️  Skipping GPU detection ($reason)"
    export DOCKER_RUNTIME=""
    export USE_GPU="false"
}

# Add the GPU compose overlay to COMPOSE_FILES. Must be called after detect_environment().
# Usage: add_gpu_overlay
add_gpu_overlay() {
    if [ "$DOCKER_RUNTIME" != "nvidia" ]; then
        return
    fi

    if [ -f "deploy/compose/docker-compose.gpu.yml" ]; then
        COMPOSE_FILES="$COMPOSE_FILES -f deploy/compose/docker-compose.gpu.yml"
        echo "🎯 Adding GPU overlay (deploy/compose/docker-compose.gpu.yml) for NVIDIA acceleration"
    fi
}

# Append the NAS/NVMe storage overlay to $COMPOSE_FILES if requested explicitly
# via --nas OR auto-detected from custom storage path env vars. This mirrors
# the block inside start_app so rebuild-backend/rebuild-frontend can keep
# NAS-mounted deployments pointing at their real data paths.
add_nas_overlay() {
    # Auto-detect when storage path env vars are set (same rule as start).
    if [ -z "$NAS_FLAG" ] && { [ -n "$MINIO_NAS_PATH" ] || [ -n "$POSTGRES_DATA_PATH" ] || [ -n "$OPENSEARCH_DATA_PATH" ]; }; then
        NAS_FLAG="--nas"
        echo "ℹ️  Auto-detected custom storage paths in .env, enabling NAS overlay"
    fi
    if [ -z "$NAS_FLAG" ]; then
        return
    fi
    if [ ! -f "deploy/compose/docker-compose.nas.yml" ]; then
        echo "⚠️  --nas specified but deploy/compose/docker-compose.nas.yml not found"
        return
    fi
    NAS_PATH="${MINIO_NAS_PATH:-/mnt/nas/opentranscribe-minio}"
    PG_PATH="${POSTGRES_DATA_PATH:-/mnt/nvm/opentranscribe/pg}"
    OS_PATH="${OPENSEARCH_DATA_PATH:-/mnt/nvm/opentranscribe/os}"
    # Sanity-check the NAS mount is reachable. DB/OS paths are NVMe-local and
    # almost always present; NAS is the one that can silently unmount.
    if [ ! -d "$NAS_PATH" ]; then
        echo "❌ NAS path not accessible: $NAS_PATH"
        echo "   Ensure NAS is mounted and set MINIO_NAS_PATH in .env"
        exit 1
    fi
    COMPOSE_FILES="$COMPOSE_FILES -f deploy/compose/docker-compose.nas.yml"
    echo "💾 Adding custom storage overlay (deploy/compose/docker-compose.nas.yml)"
    echo "   MinIO media:  $NAS_PATH"
    echo "   PostgreSQL:   $PG_PATH"
    echo "   OpenSearch:   $OS_PATH"
}
