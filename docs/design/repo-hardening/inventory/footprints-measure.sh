#!/usr/bin/env bash
# footprints-measure.sh: measure the memory of every service of ONE running throwaway stack, for
# the footprint table (plan 05, FP-1; note: inventory/footprints.md, which names each run id).
#
# It starts and removes NO stack. It works on a stack the coordinator started
# (`./opentr.sh start dev --fresh <name> --port-offset <N>`) and finds every container by its
# compose project and service labels (scripts/lib/compose-project.sh says why).
#
# Phases (each writes rows; --phases picks a subset, default "standard merged optional"):
#   standard  idle memory of every service, then one upload through the API: peak memory per
#             service, seconds from upload to "completed", and the wait of a no-op task on the
#             `cpu` queue during the load (the baseline of the merged run).
#   merged    for each --concurrency value: stops the absorbed worker containers, takes the
#             queues off the stock CPU worker (`celery control cancel_consumer`), runs ONE merged
#             worker beside it in the same container, repeats the upload and the wait probe, and
#             records the merged worker's own memory (PSS, which counts shared pages once).
#             Everything is put back on exit, also on failure.
#   optional  stops flower and docs, restarts the frontend, checks it still serves; starts them
#             again. A dev frontend (Vite, no nginx) is recorded as "skipped".
#   heap      for each --heap value: exports OPENSEARCH_JAVA_OPTS, runs --heap-restart-cmd (the
#             launcher line that started the stack: only the launcher knows the stack's ports
#             and overlays), checks the search container really got the heap, repeats the
#             upload, runs --search-check, records the search container's memory and the verdict.
#
# Memory is `docker stats --no-stream` (usage minus inactive file cache, Docker's own figure),
# plus the container's cgroup v2 `memory.peak` where the kernel has it (exact, not sampled).
#
# Output, in --out (default .claude/tmp/footprints/<UTC stamp>, git-ignored):
#   services.tsv  run  service  container  idle_bytes  peak_bytes  cgroup_peak_bytes  samples
#   runs.tsv      run  metric  value  unit
#
# It signals no process: workers end by `docker stop` (SIGTERM, with the container's own grace
# period) or by Celery's `control shutdown`. It refuses a project that is not `otfresh-*` unless
# --allow-project is given, so it can never stop a worker of the live stack by accident.
#
# Usage: footprints-measure.sh --project otfresh-<name> --clip <media file>
#          [--api-base http://127.0.0.1:<port>/api] [--phases "standard merged optional heap"]
#          [--concurrency "2 4 <cores>"] [--absorb "celery-nlp-worker celery-redaction"]
#          [--heap "512m 1g 2g"] [--heap-restart-cmd '<launcher line>'] [--search-check '<cmd>']
#          [--search-query <word>] [--job-timeout 1800] [--out <dir>] [--allow-project]
#        footprints-measure.sh --help
# Env:   FP_EMAIL, FP_PASSWORD (default: the seeded admin of a fresh dev stack).
# Exit:  0 measured, 1 a measurement failed, 2 usage or environment error.
set -euo pipefail

REPO_ROOT="$(git -C "$(dirname "${BASH_SOURCE[0]}")" rev-parse --show-toplevel)"
PROJECT="" CLIP="" API_BASE="" OUT="" ALLOW_PROJECT=0
PHASES="standard merged optional"
CONCURRENCY="2 4 $(nproc)"
ABSORB="celery-nlp-worker celery-redaction"
HEAPS="512m 1g 2g" HEAP_RESTART_CMD="" SEARCH_CHECK="" SEARCH_QUERY="the"
JOB_TIMEOUT=1800
SAMPLE_EVERY=2 IDLE_SAMPLES=5 SETTLE_SECONDS=60
MERGED_HOST="fp1-merged"
CPU_QUEUES="cpu utility voiceprint-upgrade"

usage() { sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed '$d; s/^# \{0,1\}//'; }
# shellcheck source=scripts/lib/log.sh
source "$REPO_ROOT/scripts/lib/log.sh"

while (($#)); do
    case "$1" in
        --project)
            PROJECT="$2"; shift 2
            ;;
        --clip)
            CLIP="$2"; shift 2
            ;;
        --api-base)
            API_BASE="$2"; shift 2
            ;;
        --phases)
            PHASES="$2"; shift 2
            ;;
        --concurrency)
            CONCURRENCY="$2"; shift 2
            ;;
        --absorb)
            ABSORB="$2"; shift 2
            ;;
        --heap)
            HEAPS="$2"; shift 2
            ;;
        --heap-restart-cmd)
            HEAP_RESTART_CMD="$2"; shift 2
            ;;
        --search-check)
            SEARCH_CHECK="$2"; shift 2
            ;;
        --search-query)
            SEARCH_QUERY="$2"; shift 2
            ;;
        --job-timeout)
            JOB_TIMEOUT="$2"; shift 2
            ;;
        --out)
            OUT="$2"; shift 2
            ;;
        --allow-project)
            ALLOW_PROJECT=1; shift
            ;;
        --help | -h)
            usage; exit 0
            ;;
        *) die "unknown argument: $1 (see --help)" 2 ;;
    esac
done

[[ -n "$PROJECT" ]] || die "--project is required" 2
[[ -f "$CLIP" ]] || die "--clip must name a media file" 2
[[ "$PROJECT" == otfresh-* || "$ALLOW_PROJECT" == 1 ]] ||
    die "project '$PROJECT' is not otfresh-*: refusing to stop workers of a stack that may hold data" 2
for tool in docker curl python3 awk; do
    command -v "$tool" >/dev/null || die "$tool not found" 2
done

OUT="${OUT:-$REPO_ROOT/.claude/tmp/footprints/$(date -u +%Y%m%dT%H%M%SZ)}"
mkdir -p "$OUT"
SAMPLES="$OUT/samples.tsv" SERVICES="$OUT/services.tsv" RUNS="$OUT/runs.tsv"
: >"$SAMPLES"
printf 'run\tservice\tcontainer\tidle_bytes\tpeak_bytes\tcgroup_peak_bytes\tsamples\n' >"$SERVICES"
printf 'run\tmetric\tvalue\tunit\n' >"$RUNS"

# ---- containers, by label ---------------------------------------------------------------------
container_of() { # service -> container name ("" when the service has no container)
    docker ps -a --filter "label=com.docker.compose.project=$PROJECT" \
        --filter "label=com.docker.compose.service=$1" --format '{{.Names}}' | head -n 1
}
running_pairs() { # "service<TAB>container" for every running container of the project
    docker ps --filter "label=com.docker.compose.project=$PROJECT" \
        --format '{{.Label "com.docker.compose.service"}}\t{{.Names}}'
}
[[ -n "$(running_pairs)" ]] || die "no running container carries project label '$PROJECT'" 2

BACKEND="$(container_of backend)"
CPU_WORKER="$(container_of celery-cpu-worker)"
[[ -n "$BACKEND" && -n "$CPU_WORKER" ]] || die "project '$PROJECT' has no backend or celery-cpu-worker" 2
if [[ -z "$API_BASE" ]]; then
    published="$(docker port "$BACKEND" 8080/tcp | head -n 1)"
    [[ -n "$published" ]] || die "backend publishes no port: pass --api-base" 2
    API_BASE="http://127.0.0.1:${published##*:}/api"
fi
export API_BASE
# shellcheck source=scripts/release-tests/lib/api-client.sh
source "$REPO_ROOT/scripts/release-tests/lib/api-client.sh"

run_row() { printf '%s\t%s\t%s\t%s\n' "$1" "$2" "$3" "$4" >>"$RUNS"; }

# ---- sampling ---------------------------------------------------------------------------------
to_bytes='
function bytes(v,  n, u) { n = v; sub(/[A-Za-z]+$/, "", n); u = v; sub(/^[0-9.]+/, "", u)
    m["B"]=1; m["kB"]=1000; m["MB"]=1e6; m["GB"]=1e9; m["KiB"]=1024; m["MiB"]=1048576; m["GiB"]=1073741824
    return int(n * m[u]) }'
sample_once() { # run tag
    local names
    mapfile -t names < <(running_pairs | cut -f2)
    timeout 60 docker stats --no-stream --format '{{.Name}}\t{{.MemUsage}}' "${names[@]}" |
        awk -F'\t' -v run="$1" -v tag="$2" -v now="$(date +%s)" "$to_bytes"'
            { split($2, part, " "); print now "\t" run "\t" tag "\t" $1 "\t" bytes(part[1]) }' >>"$SAMPLES"
}
SAMPLER_PID=""
start_sampler() { # run   (bounded: it ends with the job, or after the job timeout plus settle)
    local run="$1" deadline=$(($(date +%s) + JOB_TIMEOUT + SETTLE_SECONDS + 120))
    : >"$OUT/.sampling"
    (while [[ -e "$OUT/.sampling" ]] && (($(date +%s) < deadline)); do
        sample_once "$run" load || true
        sleep "$SAMPLE_EVERY"
    done) &
    SAMPLER_PID=$!
}
stop_sampler() {
    rm -f "$OUT/.sampling"
    [[ -z "$SAMPLER_PID" ]] || wait "$SAMPLER_PID" 2>/dev/null || true
    SAMPLER_PID=""
}
cgroup_peak() { # container -> bytes, or "" (cgroup v1, or a kernel without memory.peak)
    timeout 20 docker exec "$1" cat /sys/fs/cgroup/memory.peak 2>/dev/null || true
}
write_service_rows() { # run
    local run="$1" service container peak
    while IFS=$'\t' read -r service container; do
        peak="$(cgroup_peak "$container")"
        python3 -I - "$SAMPLES" "$run" "$service" "$container" "$peak" >>"$SERVICES" <<'PY'
import statistics, sys
path, run, service, container, cgroup_peak = sys.argv[1:6]
idle, load = [], []
for line in open(path):
    _, row_run, tag, name, value = line.rstrip("\n").split("\t")
    if row_run == run and name == container:
        (idle if tag == "idle" else load).append(int(value))
idle_value = int(statistics.median(idle)) if idle else ""
peak_value = max(idle + load) if idle or load else ""
print(run, service, container, idle_value, peak_value, cgroup_peak, len(idle) + len(load), sep="\t")
PY
    done < <(running_pairs)
}

# ---- the load: one upload, and the wait of a no-op task ----------------------------------------
# `celery.accumulate` is one of Celery's built-in tasks and does nothing; sent to the `cpu` queue
# it measures how long an interactive CPU task waits for a free pool process.
probe_wait() { # -> seconds, or "timeout"
    timeout 150 docker exec "$CPU_WORKER" python -c '
import time
from app.core.celery import celery_app
start = time.monotonic()
try:
    celery_app.send_task("celery.accumulate", args=[1], queue="cpu").get(timeout=120)
    print(f"{time.monotonic() - start:.3f}")
except Exception:
    print("timeout")' 2>/dev/null | tail -n 1 || echo timeout
}
one_job() { # run
    local run="$1" uuid started waits=() wait_value hits
    for _ in $(seq "$IDLE_SAMPLES"); do
        sample_once "$run" idle
        sleep "$SAMPLE_EVERY"
    done
    run_row "$run" cpu_task_wait_idle "$(probe_wait)" s
    started=$(date +%s)
    start_sampler "$run"
    uuid="$(ac_upload_file "$CLIP")"
    (ac_wait_for_file_status "$uuid" "$JOB_TIMEOUT") &
    local waiter=$!
    while kill -0 "$waiter" 2>/dev/null; do # kill -0 only asks whether the waiter still runs
        wait_value="$(probe_wait)"
        waits+=("$wait_value")
        sleep 5
    done
    if wait "$waiter"; then
        run_row "$run" upload_to_completed "$(($(date +%s) - started))" s
    else
        run_row "$run" upload_to_completed failed s
        stop_sampler
        return 1
    fi
    # Post-processing (search indexing, redaction, summaries) runs after "completed".
    local settle_end=$(($(date +%s) + SETTLE_SECONDS))
    while (($(date +%s) < settle_end)); do
        waits+=("$(probe_wait)")
        sleep 5
    done
    stop_sampler
    run_row "$run" cpu_task_wait_under_load_max "$(printf '%s\n' "${waits[@]}" | sort -g | tail -n 1)" s
    run_row "$run" cpu_task_wait_samples "${#waits[@]}" count
    hits="$(ac_curl -G "$API_BASE/search" --data-urlencode "q=$SEARCH_QUERY" |
        python3 -I -c 'import json,sys; print(json.load(sys.stdin).get("total", "unreadable"))' || echo failed)"
    run_row "$run" search_hits "$hits" count
    write_service_rows "$run"
}

# ---- phases -----------------------------------------------------------------------------------
phase_standard() {
    local engine
    engine="$(container_of ot-engine)"
    [[ -z "$engine" ]] || run_row standard engine_profiles "$(docker inspect "$engine" \
        --format '{{range .Config.Env}}{{println .}}{{end}}' | grep -E '^OT_ENGINE__(GPU|CPU)__PROFILE=' | paste -sd, -)" env
    run_row standard clip_bytes "$(stat -c %s "$CLIP")" bytes
    one_job standard
}

STOPPED=() CANCELLED=0 MERGED_UP=0 WORKER_HOST=""
celery_in_cpu() { timeout 60 docker exec "$CPU_WORKER" celery -A app.core.celery "$@"; }
restore_merged() {
    if ((MERGED_UP)); then
        celery_in_cpu control shutdown -d "$MERGED_HOST@$WORKER_HOST" >/dev/null 2>&1 || true
        MERGED_UP=0
        sleep 10
    fi
    if ((CANCELLED)); then
        for queue in $CPU_QUEUES; do
            celery_in_cpu control add_consumer "$queue" -d "cpu-processor@$WORKER_HOST" >/dev/null || true
        done
        CANCELLED=0
    fi
    if ((${#STOPPED[@]})); then
        docker start "${STOPPED[@]}" >/dev/null || true
        STOPPED=()
    fi
}
restore_all() {
    stop_sampler
    restore_merged
    local name
    for name in "${OPTIONAL_STOPPED[@]:-}"; do [[ -z "$name" ]] || docker start "$name" >/dev/null || true; done
}
OPTIONAL_STOPPED=()
trap restore_all EXIT

phase_merged() {
    local service container queues merged_queues concurrency run pss deadline
    WORKER_HOST="$(docker exec "$CPU_WORKER" hostname)"
    merged_queues="${CPU_QUEUES// /,}"
    for service in $ABSORB; do
        container="$(container_of "$service")"
        [[ -n "$container" ]] || die "absorbed service '$service' has no container in '$PROJECT'" 2
        # The queues the absorbed worker serves, read from its own command line.
        queues="$(docker inspect "$container" --format '{{join .Config.Cmd " "}}' |
            sed -n 's/.* -Q \([^ ]*\).*/\1/p')"
        [[ -n "$queues" ]] || die "cannot read -Q from the command of '$container'" 2
        merged_queues+=",$queues"
    done
    run_row merged queues "$merged_queues" list
    for concurrency in $CONCURRENCY; do
        run="merged-c$concurrency"
        print_info "$run: stopping $ABSORB, moving $merged_queues to one worker"
        for service in $ABSORB; do
            container="$(container_of "$service")"
            docker stop "$container" >/dev/null
            STOPPED+=("$container")
        done
        CANCELLED=1
        for queue in $CPU_QUEUES; do
            celery_in_cpu control cancel_consumer "$queue" -d "cpu-processor@$WORKER_HOST" >/dev/null
        done
        MERGED_UP=1
        docker exec -d "$CPU_WORKER" celery -A app.core.celery worker --loglevel=warning \
            -Q "$merged_queues" --concurrency="$concurrency" --max-tasks-per-child=20 \
            --hostname "$MERGED_HOST@%h" -E
        deadline=$(($(date +%s) + 120))
        until celery_in_cpu inspect ping -d "$MERGED_HOST@$WORKER_HOST" --timeout 5 >/dev/null 2>&1; do
            (($(date +%s) < deadline)) || {
                print_info "$run: merged worker never answered ping"; return 1
            }
            sleep 3
        done
        one_job "$run"
        # PSS of the merged worker's processes only: the stock worker idles in the same container.
        pss="$(docker exec "$CPU_WORKER" sh -c '
            total=0
            for dir in /proc/[0-9]*; do
                if tr "\0" " " <"$dir/cmdline" 2>/dev/null | grep -q "'"$MERGED_HOST"'@"; then
                    kb=$(awk "/^Pss:/ {print \$2}" "$dir/smaps_rollup" 2>/dev/null || echo 0)
                    total=$((total + ${kb:-0}))
                fi
            done
            echo $((total * 1024))')"
        run_row "$run" merged_worker_pss_after_job "$pss" bytes
        restore_merged
    done
}

phase_optional() {
    local frontend status service container
    frontend="$(container_of frontend)"
    [[ -n "$frontend" ]] || {
        run_row optional frontend_without_flower_docs "no frontend" verdict; return 0
    }
    if ! docker exec "$frontend" sh -c 'command -v nginx' >/dev/null 2>&1; then
        run_row optional frontend_without_flower_docs "skipped: frontend has no nginx (dev Vite)" verdict
        return 0
    fi
    for service in flower docs; do
        container="$(container_of "$service")"
        [[ -z "$container" ]] || {
            docker stop "$container" >/dev/null
            OPTIONAL_STOPPED+=("$container")
        }
    done
    docker restart "$frontend" >/dev/null
    sleep 10
    for path in / /flower/ /docs/; do
        status="$(docker exec "$frontend" sh -c \
            "curl -s -o /dev/null -w '%{http_code}' --max-time 10 http://127.0.0.1:8080$path" || echo none)"
        run_row optional "http_status$path" "$status" code
    done
    run_row optional frontend_state "$(docker inspect "$frontend" --format '{{.State.Status}}')" state
    docker start "${OPTIONAL_STOPPED[@]}" >/dev/null
    OPTIONAL_STOPPED=()
}

phase_heap() {
    local heap run search search_env deadline verdict
    [[ -n "$HEAP_RESTART_CMD" ]] || die "the heap phase needs --heap-restart-cmd (the launcher line of this stack)" 2
    for heap in $HEAPS; do
        run="heap-$heap"
        export OPENSEARCH_JAVA_OPTS="-Xms$heap -Xmx$heap"
        print_info "$run: $HEAP_RESTART_CMD"
        (cd "$REPO_ROOT" && timeout 1800 bash -c "$HEAP_RESTART_CMD") >"$OUT/$run.restart.log" 2>&1 ||
            {
                run_row "$run" verdict "restart failed (see $run.restart.log)" verdict; continue
            }
        search="$(container_of opensearch)"
        search_env="$(docker inspect "$search" --format '{{range .Config.Env}}{{println .}}{{end}}')"
        grep -qx "OPENSEARCH_JAVA_OPTS=-Xms$heap -Xmx$heap" <<<"$search_env" ||
            die "$run: the search container did not get the heap (the launcher overrode it)" 2
        deadline=$(($(date +%s) + 300))
        until [[ "$(docker inspect "$search" --format '{{.State.Health.Status}}')" == healthy ]]; do
            (($(date +%s) < deadline)) || {
                run_row "$run" verdict "search never healthy" verdict; continue 2
            }
            sleep 5
        done
        ac_wait_for_health 300 >/dev/null 2>&1 || true
        ac_login "${FP_EMAIL:-admin@example.com}" "${FP_PASSWORD:-password}"
        verdict=pass
        one_job "$run" || verdict="job failed"
        if [[ "$verdict" == pass && -n "$SEARCH_CHECK" ]]; then
            (cd "$REPO_ROOT" && timeout 1800 bash -c "$SEARCH_CHECK") >"$OUT/$run.search.log" 2>&1 ||
                verdict="search check failed (see $run.search.log)"
        fi
        run_row "$run" verdict "$verdict" verdict
        run_row "$run" search_oom_killed "$(docker inspect "$search" --format '{{.State.OOMKilled}}')" bool
    done
    unset OPENSEARCH_JAVA_OPTS
}

ac_login "${FP_EMAIL:-admin@example.com}" "${FP_PASSWORD:-password}"
run_row all project "$PROJECT" name
run_row all host_cores "$(nproc)" count
failed=0
for phase in $PHASES; do
    case "$phase" in
        standard)
            print_info "phase standard"
            phase_standard || failed=1
            ;;
        merged)
            print_info "phase merged"
            phase_merged || failed=1
            ;;
        optional)
            print_info "phase optional"
            phase_optional || failed=1
            ;;
        heap)
            print_info "phase heap"
            phase_heap || failed=1
            ;;
        *) die "unknown phase: $phase" 2 ;;
    esac
done
print_info "wrote $SERVICES and $RUNS"
trap - EXIT
restore_all
exit "$failed"
