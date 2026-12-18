#!/usr/bin/env bash
# opentr.sh bench: the isolated upload-speed benchmark stack.
# Sourced by opentr.sh, never run on its own.

# Container-name prefix for the bench stack. deploy/compose/dev/docker-compose.bench.yml overrides
# container_name to otbench-* on EVERY service precisely so a bench stack can
# coexist with the dev stack, so any `docker ps`/`docker inspect`/`docker exec`
# in the bench flow MUST address otbench-*, never opentranscribe-* (issue #399).
# Matching on the dev names made the engine gate validate the one stack the
# benchmark must not touch: it aborted when only the bench stack was up, and
# passed when the dev stack was up even if the bench worker was missing.
BENCH_CONTAINER_PREFIX="otbench"

# Poll the bench backend container until it reports healthy (deterministic
# replacement for blind `sleep`s in the bench flow).
# Usage: wait_for_bench_backend_health   (gives up after 180 s)
wait_for_bench_backend_health() {
    local timeout=180
    local interval=3
    local elapsed=0
    local status
    local container="${BENCH_CONTAINER_PREFIX}-backend"
    while [ "$elapsed" -lt "$timeout" ]; do
        status="$(docker inspect -f '{{.State.Health.Status}}' "$container" 2>/dev/null || echo "")"
        if [ "$status" = "healthy" ]; then
            echo "✅ Bench backend is healthy! (${elapsed}s)"
            return 0
        fi
        sleep "$interval"
        elapsed=$((elapsed + interval))
        echo "⏳ Waiting for bench backend... (${elapsed}/${timeout}s, status: ${status:-starting})"
    done
    echo "⚠️ Bench backend health check timed out after ${timeout}s, continuing anyway..."
    docker logs --tail 20 "$container" 2>/dev/null || true
    return 1
}

# Usage: opentr_cmd_bench bench <subcommand> [args] (the full command line).
opentr_cmd_bench() {
    local -a bench_compose
    # Isolated upload-speed A/B benchmark — never touches NAS data.
    # Uses deploy/compose/dev/docker-compose.bench.yml which mounts fresh named volumes for
    # postgres, minio, and opensearch, completely separate from the NAS dataset.
    BENCH_SUBCOMMAND="${2:-help}"
    bench_stack_env
    # Named volumes are <compose project>_<volume>; the project is the one compose resolves for
    # this checkout, not a literal (a differently named directory has different volumes).
    BENCH_VOLUME_PREFIX="$(ot_compose_project)"

    case "$BENCH_SUBCOMMAND" in
        start)
            BENCH_TARGET="${3:-current}"

            if [[ "$BENCH_TARGET" == "master" ]]; then
                TARGET_BRANCH="master"
            elif [[ "$BENCH_TARGET" == "branch" ]]; then
                # Legacy alias for the upload-speed benchmark — kept for back-compat.
                TARGET_BRANCH="feat/upload-speed-improvement"
            elif [[ "$BENCH_TARGET" == "current" || "$BENCH_TARGET" == "." ]]; then
                TARGET_BRANCH="$(git branch --show-current)"
                if [[ -z "$TARGET_BRANCH" ]]; then
                    echo "❌ Could not determine current branch (detached HEAD?)"
                    exit 1
                fi
            else
                # Treat as a literal branch name — verify it exists locally.
                if git show-ref --verify --quiet "refs/heads/$BENCH_TARGET"; then
                    TARGET_BRANCH="$BENCH_TARGET"
                else
                    echo "❌ Unknown target '$BENCH_TARGET'. Use 'master', 'branch', 'current', or a local branch name."
                    exit 1
                fi
            fi

            echo "🧪 Preparing bench environment for: $BENCH_TARGET ($TARGET_BRANCH)"
            echo ""

            # GPU safety check before touching anything
            if ! nvidia-smi --query-gpu=index,name,memory.used,utilization.gpu \
                --format=csv,noheader 2>/dev/null; then
                echo "❌ nvidia-smi failed — check GPU state before benchmarking. Aborting."
                exit 1
            fi
            echo ""

            # Stop any running bench stack cleanly
            echo "🛑 Stopping any running bench stack..."
            # Drain otbench-celery-worker before `down` reaches it (issue #782) -- a real GPU
            # worker, not a mock.
            ot_drain_gpu_workers "${BENCH_COMPOSE:?set by bench_stack_env}"
            # Use 'down' (not 'stop') so containers are removed before volume rm.
            # docker volume rm fails silently when stopped containers still reference it.
            read -r -a bench_compose <<<"${BENCH_COMPOSE:?set by bench_stack_env}"
            docker compose "${bench_compose[@]}" down --remove-orphans 2>/dev/null || true

            # Wipe bench volumes so each run starts with an empty DB/MinIO/OpenSearch/Redis
            echo "🗑  Wiping bench volumes for clean run..."
            docker volume rm \
                "${BENCH_VOLUME_PREFIX}_postgres_bench_data" \
                "${BENCH_VOLUME_PREFIX}_minio_bench_data" \
                "${BENCH_VOLUME_PREFIX}_redis_bench_data" \
                "${BENCH_VOLUME_PREFIX}_opensearch_bench_data" \
                "${BENCH_VOLUME_PREFIX}_flower_bench_data" \
                "${BENCH_VOLUME_PREFIX}_app_bench_data" \
                "${BENCH_VOLUME_PREFIX}_audit_fallback_bench_data" 2>/dev/null || true

            # Switch git branch
            CURRENT_BRANCH="$(git branch --show-current)"
            if [[ "$CURRENT_BRANCH" != "$TARGET_BRANCH" ]]; then
                echo "🔀 Switching from $CURRENT_BRANCH → $TARGET_BRANCH..."
                git checkout "$TARGET_BRANCH" || {
                    echo "❌ git checkout failed"; exit 1
                }
            fi

            echo ""
            echo "🚀 Starting bench stack on $TARGET_BRANCH (no NAS, fresh volumes)..."
            read -r -a bench_compose <<<"${BENCH_COMPOSE:?set by bench_stack_env}"
            if ! docker compose "${bench_compose[@]}" up -d --build; then
                echo "❌ Bench stack failed to build/start -- see the output above."
                exit 1
            fi

            echo ""
            echo "⏳ Waiting for bench backend to become healthy..."
            wait_for_bench_backend_health
            docker ps --format 'table {{.Names}}\t{{.Status}}' | grep "$BENCH_CONTAINER_PREFIX"
            echo ""
            echo "✅ Bench stack ready on $TARGET_BRANCH."
            if [[ "$TARGET_BRANCH" == "master" ]]; then
                echo "   Run:  ./opentr.sh bench run /tmp/master_full.csv"
            else
                echo "   Run:  ./opentr.sh bench run /tmp/branch_after.csv"
            fi
            ;;

        stop)
            echo "🛑 Stopping bench stack..."
            ot_drain_gpu_workers "${BENCH_COMPOSE:?set by bench_stack_env}"
            read -r -a bench_compose <<<"${BENCH_COMPOSE:?set by bench_stack_env}"
            docker compose "${bench_compose[@]}" stop
            echo "✅ Bench stack stopped. Volumes preserved. Use 'bench clean' to wipe."
            ;;

        clean)
            echo "🗑  Stopping bench stack and wiping all bench volumes..."
            ot_drain_gpu_workers "${BENCH_COMPOSE:?set by bench_stack_env}"
            read -r -a bench_compose <<<"${BENCH_COMPOSE:?set by bench_stack_env}"
            docker compose "${bench_compose[@]}" down --remove-orphans 2>/dev/null || true
            docker volume rm \
                "${BENCH_VOLUME_PREFIX}_postgres_bench_data" \
                "${BENCH_VOLUME_PREFIX}_minio_bench_data" \
                "${BENCH_VOLUME_PREFIX}_redis_bench_data" \
                "${BENCH_VOLUME_PREFIX}_opensearch_bench_data" \
                "${BENCH_VOLUME_PREFIX}_flower_bench_data" \
                "${BENCH_VOLUME_PREFIX}_app_bench_data" \
                "${BENCH_VOLUME_PREFIX}_audit_fallback_bench_data" 2>/dev/null || true
            echo "✅ Bench volumes wiped."
            ;;

        run)
            OUTPUT_CSV="${3:-}"
            FIXTURES_DIR="${4:-benchmark/test_audio}"

            # Auto-detect which script to use based on current branch
            CURRENT_BRANCH="$(git branch --show-current)"
            if [[ "$CURRENT_BRANCH" == "master" ]]; then
                BENCH_SCRIPT="/tmp/benchmark_upload_baseline.py"
                DEFAULT_CSV="/tmp/master_full_$(date +%Y%m%d_%H%M%S).csv"
            else
                BENCH_SCRIPT="scripts/bench/benchmark_upload_baseline.py"
                DEFAULT_CSV="/tmp/branch_after_$(date +%Y%m%d_%H%M%S).csv"
            fi
            [[ -z "$OUTPUT_CSV" ]] && OUTPUT_CSV="$DEFAULT_CSV"

            if [[ ! -f "$BENCH_SCRIPT" ]]; then
                echo "❌ Benchmark script not found: $BENCH_SCRIPT"
                if [[ "$CURRENT_BRANCH" == "master" ]]; then
                    echo "   Copy it first: git show feat/upload-speed-improvement:scripts/bench/benchmark_upload_baseline.py > /tmp/benchmark_upload_baseline.py"
                fi
                exit 1
            fi

            echo "🧪 Upload benchmark — branch: $CURRENT_BRANCH"
            echo "   Script:   $BENCH_SCRIPT"
            echo "   Fixtures: $FIXTURES_DIR"
            echo "   Output:   $OUTPUT_CSV"
            echo ""
            nvidia-smi --query-gpu=index,name,memory.used,utilization.gpu --format=csv,noheader
            echo ""

            # The venv is made on the host, so ShellCheck cannot follow it (wiki SC1091).
            # shellcheck source=/dev/null
            source backend/venv/bin/activate
            BENCHMARK_EMAIL=admin@example.com BENCHMARK_PASSWORD=password \
                python3 "$BENCH_SCRIPT" "$FIXTURES_DIR" "$OUTPUT_CSV"
            ;;

        status)
            echo "=== Bench Containers ==="
            docker ps --format 'table {{.Names}}\t{{.Status}}' | grep "$BENCH_CONTAINER_PREFIX" || echo "(none running)"
            echo ""
            echo "=== GPU State ==="
            nvidia-smi --query-gpu=index,name,memory.used,utilization.gpu --format=csv,noheader
            echo ""
            echo "=== Bench Volumes ==="
            docker volume ls | grep bench || echo "(none)"
            echo ""
            echo "=== Current Branch ==="
            git branch --show-current
            ;;

        compare)
            bench_compare "${3:-}" "${4:-}"
            exit $?
            ;;

        all | phase)
            # End-to-end engine benchmark orchestrator (scripts/bench/run_benchmark.py).
            # Fully self-contained: it stands up the isolated otbench stack, uploads
            # the corpus like a user, collects metrics, and tears down per phase.
            # Never touches dev/NAS data (project otbench, *_bench_data volumes only).
            if ! nvidia-smi >/dev/null 2>&1; then
                echo "❌ nvidia-smi failed — check GPU state before benchmarking. Aborting."
                exit 1
            fi
            # Pass remaining args straight through (e.g. --smoke / --quick / --full / --phases / --conc).
            ORCH_ARGS=("${@:3}")
            if [[ "$BENCH_SUBCOMMAND" == "phase" ]]; then
                PHASE_NAME="${3:-}"
                if [[ -z "$PHASE_NAME" || "$PHASE_NAME" == --* ]]; then
                    echo "❌ Usage: ./opentr.sh bench phase <name> [--smoke|--quick|--full] [--conc N] [--gpu N]"
                    exit 1
                fi
                ORCH_ARGS=(--phases "$PHASE_NAME" "${@:4}")
            fi
            echo "🧪 End-to-end engine benchmark — branch: $(git branch --show-current)"
            backend/venv/bin/python scripts/bench/run_benchmark.py "${ORCH_ARGS[@]}"
            ;;

        collate)
            # Aggregate all per-level metrics.json into master + whitepaper tables.
            backend/venv/bin/python scripts/bench/collate_benchmark.py "${@:3}"
            ;;

        parity)
            # Export, score, gate a finished run (#1171). Reads results, starts no stack.
            bench_parity "${@:3}"
            exit $?
            ;;

        rag)
            bench_rag "${@:3}"
            ;;

        help | *)
            echo "🧪 Benchmark subcommands (isolated from NAS data):"
            echo "  bench all [--smoke|--quick|--full] [--phases a,b]  - Full end-to-end run (all phases, all metrics)"
            echo "  bench phase <name> [--smoke|--quick|--full] [--gpu N]     - Run a single phase end-to-end"
            echo "  bench collate                            - Aggregate metrics into master + whitepaper tables"
            echo "  bench start [master|branch|current|<name>]- Wipe bench volumes, switch branch, start bench stack (default: current)"
            echo "  bench stop                               - Stop bench stack (keep volumes)"
            echo "  bench clean                              - Stop bench stack and wipe all bench volumes"
            echo "  bench run [output.csv] [fixtures_dir]    - Run upload-speed benchmark on current branch"
            echo "  bench rag --fresh <name> [args]          - Retrieval quality (nDCG/recall/MRR) over an injected eval corpus"
            echo "  bench parity --set S --family F --system L --run DIR --db-container C - Export, score, gate a run (--help)"
            echo "  bench status                             - Show bench containers, GPU state, volumes"
            echo "  bench compare <master.csv> <branch.csv>  - Print side-by-side speedup table"
            echo ""
            echo "  Phases: a6000_solo, ti_solo, dual_gpu_scale, duration_curve"
            echo "  Tiers:  --smoke (validate, minutes) -> --quick (~10-15h) -> --full (~58h, paper)"
            echo "  Add --fresh to wipe prior results for a clean run; resume is automatic otherwise."
            ;;
    esac
}
