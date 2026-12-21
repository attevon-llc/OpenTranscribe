#!/bin/bash
# Isolated --fresh stack for release stages that need a running app (currently `test`).
#
# Why: a gate run against the long-lived dev stack depends on whatever that database holds
# (the seeded admin's password aged past the 60-day expiry, set must_change_password, and
# every authenticated test 403'd `password_change_required`). A `--fresh` deployment has its
# own compose project + named volumes, a clean migrated schema, a new bootstrap admin, and
# opentr.sh NEVER loads the NAS/bind overlay for it. This lib only drives opentr.sh's existing
# --fresh machinery; it owns no compose knowledge of its own.
#
# Configuration (env), all optional:
#   RELEASE_TEST_FRESH_NAME   deployment name   default: rel-<VERSION with dots as dashes>, e.g. rel-0-6-1
#   RELEASE_TEST_PORT_OFFSET  host-port offset  default: 400
#   RELEASE_TEST_KEEP=1       leave the stack up at exit (diagnosis)
#   RELEASE_TEST_FAST_VOLUMES  space-separated `volume:size` pairs backed by tmpfs
#                              default: "opensearch_data:48g postgres_data:12g"; empty disables
# Why tmpfs: this host's docker root (/mnt/nas/docker) is network storage, so a named volume's
# fsync takes seconds. OpenSearch persists cluster state on every create-index and answered 503
# `process_cluster_event_timeout_exception` (10-20 s per index even idle), which failed 76
# search/speaker/summary tests and stalled the integration phase. The data is throwaway.
# The OpenSearch size is NOT arbitrary: docker-compose.yml sets ABSOLUTE disk watermarks
# (low 30gb / high 20gb / flood 10gb free). An 8g tmpfs sat below all three, so OpenSearch put a
# cluster-wide create-index block and read-only-allow-delete on every index the moment it
# started (403 index_create_block_exception on 53 setup steps). tmpfs only uses RAM for
# what is written, so the cap must simply exceed the low watermark.
# The Postgres size is NOT arbitrary either: the test suite clones a 392 MB seeded world per module
# (backend/tests/fixtures/db_template.py, at most LARGE_CLONE_SLOTS = 8 alive at once) next to the
# templates and the write-ahead log. At 4g, 16+ workers filled it and 126 plan tests died at setup
# with "No space left on device" (run 4, D-027) while the host disks were nearly empty.
# The stock port set is READ from opentr.sh's FRESH_PORT_VARS, never copied here.

# shellcheck source=../lib/model-cache-dir.sh
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../lib/model-cache-dir.sh"
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../lib/fresh-stack-claim.sh"

# fresh_stack_step <label> [command...]
#   Time one setup step: a UTC start line, then `done duration_s=<n>` (stderr, so it never mixes
#   with a caller's captured stdout). With a command it runs it and returns its status; with none
#   it only stamps. The setup used to be reconstructed from file mtimes after the fact.
fresh_stack_step() {
    local label="$1" started rc=0
    shift
    echo "[$(date -u +%FT%TZ)] fresh-stack: ${label} start" >&2
    started=$SECONDS
    if [[ $# -gt 0 ]]; then
        "$@" || rc=$?
    fi
    echo "[$(date -u +%FT%TZ)] fresh-stack: ${label} done duration_s=$((SECONDS - started)) rc=${rc}" >&2
    return "$rc"
}

# fresh_stack_name <version>  -> deployment name
fresh_stack_name() {
    if [[ -n "${RELEASE_TEST_FRESH_NAME:-}" ]]; then
        echo "$RELEASE_TEST_FRESH_NAME"
        return
    fi
    local v="${1#v}"
    v="${v//[^0-9]/-}"
    echo "rel-${v:-gate}"
}

# fresh_stack_port_exports <offset> -> lines `NAME=value` (stock port + offset), from opentr.sh
fresh_stack_port_exports() {
    local offset="$1" repo="${REPO_ROOT:-.}" name base
    # Entries look like:  "POSTGRES_PORT=5176"          # postgres → :5432
    sed -n '/^FRESH_PORT_VARS=(/,/^)/p' "$repo/opentr.sh" |
        sed -n 's/^[[:space:]]*"\([A-Z_]*\)=\([0-9]*\)".*/\1 \2/p' |
        while read -r name base; do
            echo "${name}=$((base + offset))"
        done
    # The mock overlays are started LATER by run-dev-tests.sh, through opentr.sh, which treats an
    # exported <NAME>_PORT as the BASE it then offsets again (5598 became 5998). So the resolved
    # mock ports travel under a different name that opentr.sh does not read; the tests read it.
    sed -n '/^FRESH_MOCK_\(LLM\|ASR\)_PORT_VARS=(/,/^)/p' "$repo/opentr.sh" |
        sed -n 's/^[[:space:]]*"\([A-Z_]*\)=\([0-9]*\)".*/\1 \2/p' |
        while read -r name base; do
            echo "OT_RESOLVED_${name}=$((base + offset))"
        done
}

# Volumes this lib pre-creates on tmpfs; compose adopts a volume of the project-scoped name.
fresh_stack_fast_volumes() {
    echo "${RELEASE_TEST_FAST_VOLUMES-opensearch_data:48g postgres_data:12g}"
}

# fresh_stack_teardown <name>  -> same path as `opentr.sh fresh-destroy` (never signals a process)
# --keep-images: the database must be new on every run (first-run wizard), the images must not.
# A dev --fresh stack's otfresh-<name> tags survive for the next `start --no-build`; a
# --local-images stack's release legs are not project-scoped tags and were never removed.
fresh_stack_teardown() {
    local name="$1" repo="${REPO_ROOT:-.}" spec
    "$repo/opentr.sh" fresh-destroy "$name" --yes --keep-images >/dev/null 2>&1 || true
    # fresh-destroy only knows volumes compose created; ours carry no compose label.
    for spec in $(fresh_stack_fast_volumes); do
        docker volume rm "otfresh-${name}_${spec%%:*}" >/dev/null 2>&1 || true
    done
    fresh_stack_unclaim "$name"
}

# fresh_stack_export_lazy_slot: export what `gpu_slots.py slot-env <card> --kind lazy` prints (the lazy
# profile, ENGINE_RESERVED_EXTERNAL_MB and the raised OT_ENGINE__GPU__VRAM_BUDGET_MB). A card with no
# lazy slot, or GPUs that cannot be read, fail: a pinned engine is never started in a lazy slot.
fresh_stack_export_lazy_slot() {
    local card="${ENGINE_GPU_DEVICE_ID:?unset: the lazy slot is on the engine card}" out kv
    out="$(python3 "${REPO_ROOT:-.}/scripts/lib/gpu_slots.py" slot-env "$card" --kind lazy)" || return 1
    [[ -n "$out" ]] || return 1
    while IFS= read -r kv; do
        [[ -n "$kv" ]] && export "${kv?}"
        echo "   ${kv}" >&2
    done <<<"$out"
}

# fresh_stack_up <name> <offset>
# Destroys any leftover deployment of that name first (stale state => identical seed every
# run), exports the offset ports + COMPOSE_PROJECT_NAME for the gate, then starts it.
fresh_stack_up() {
    local name="$1" offset="$2" repo="${REPO_ROOT:-.}" kv spec
    shift 2
    # Remaining args are extra `opentr.sh start` flags (the stage's overlay set, LOOP_SPEED_PLAN
    # T2): the stack comes up with every overlay once, so the gate's own run-dev-tests.sh finds
    # them up and recreates nothing (a second `up` with a changed overlay set recreated every
    # app container, twice, ~3-4 min).
    local extra_flags=("$@")
    fresh_stack_step "teardown ${name}" fresh_stack_teardown "$name"
    fresh_stack_claim "$name" || return 1
    while IFS= read -r kv; do
        [[ -n "$kv" ]] && declare -gx "$kv"
    done < <(fresh_stack_port_exports "$offset")
    export COMPOSE_PROJECT_NAME="otfresh-${name}"
    # One build of the dev-only images (frontend, docs) per pipeline run, tagged for each stack
    # (scripts/lib/dev-image-share.sh); without a run id every stack builds its own, as before.
    export OT_DEV_IMAGE_SHARE_KEY="${OT_DEV_IMAGE_SHARE_KEY:-${OT_PIPELINE_RUN_ID:-}}"
    # The engine takes its card's profile budget; an inherited one is wrong on one card class or
    # the other (scripts/lib/gpu_slots.py header).
    unset OT_ENGINE__GPU__VRAM_BUDGET_MB
    # A stack in a lazy slot (FRESH_STACK_ENGINE_SLOT=lazy, test-shards.sh) is the one exception: it
    # runs the lazy profile with its neighbours reserved, as gpu_slots.py computes for its card.
    if [[ "${FRESH_STACK_ENGINE_SLOT:-own}" == lazy ]]; then
        fresh_stack_step "lazy engine slot on GPU ${ENGINE_GPU_DEVICE_ID:-?}" fresh_stack_export_lazy_slot || return 1
    fi
    for spec in $(fresh_stack_fast_volumes); do
        fresh_stack_step "volume ${spec%%:*}" docker volume create --driver local --opt type=tmpfs \
            --opt device=tmpfs --opt "o=size=${spec##*:},mode=1777" "otfresh-${name}_${spec%%:*}" >&2 || return 1
    done
    # The e2e runner and the gate address the app by URL; point them at the offset ports.
    export E2E_FRONTEND_URL="http://localhost:${FRONTEND_PORT:?unset: fresh_stack_up exports the offset ports; no guessing the live 5173}"
    export E2E_BACKEND_URL="http://localhost:${BACKEND_PORT:?unset: fresh_stack_up exports the offset ports; no guessing the live 5174}"
    fresh_stack_step "opentr.sh start dev --fresh ${name}" \
        "$repo/opentr.sh" start dev --fresh "$name" --port-offset "$offset" \
        ${extra_flags[@]+"${extra_flags[@]}"} >&2 || return 1
    fresh_stack_step "seed library and first run" fresh_stack_seed_library
}

# fresh_stack_seed_library: the same small corpus on every run (scripts/dev/seed-fresh-deployment.sh
# picks the SEED_MAX_FILES smallest files; idempotent per file). Without it the library is empty
# and tests that need a completed file skip or fail. Non-fatal by that script's own contract.
fresh_stack_seed_library() {
    local repo="${REPO_ROOT:-.}"
    [[ -f "$repo/scripts/dev/seed-fresh-deployment.sh" ]] || return 0
    BACKEND_URL="http://localhost:${BACKEND_PORT:?unset: fresh_stack_up exports the offset ports; no guessing the live 5174}" bash "$repo/scripts/dev/seed-fresh-deployment.sh" >&2 || true
    # The caller that runs the first-run wizard e2e (60-test.sh, issue #1366) needs the wizard
    # still pending, and completes it itself once that test has run.
    [[ "${FRESH_STACK_DEFER_FIRST_RUN:-0}" == "1" ]] || fresh_stack_step "first-run completion" fresh_stack_complete_first_run
    fresh_stack_step "warm frontend" fresh_stack_warm_frontend
}

# fresh_stack_warm_frontend: compile every frontend route once before the browser tests. A cold
# Vite dev server compiles a route on its first request, and three parallel browsers landing on
# an uncompiled route got the "500 / Internal Error" page (a different dark-theme a11y test each
# run; all 69 passed once warm). Routes are discovered, not listed: see warm_frontend.py.
fresh_stack_warm_frontend() {
    local repo="${REPO_ROOT:-.}" py="${REPO_ROOT:-.}/backend/venv/bin/python"
    [[ -x "$py" ]] || py="python3"
    "$py" "$repo/scripts/release/warm_frontend.py" \
        --base "http://localhost:${FRONTEND_PORT:?unset: fresh_stack_up exports the offset ports; no guessing the live 5173}" \
        --api "http://localhost:${BACKEND_PORT:?unset: fresh_stack_up exports the offset ports; no guessing the live 5174}" >&2 ||
        echo "warning: frontend warm-up failed; the first browser tests may hit a cold dev server" >&2
}

# fresh_stack_complete_first_run: a brand-new admin gets the first-run setup wizard, a modal whose
# backdrop intercepts every click, so 30 of 69 e2e smoke tests timed out on it. The e2e fixtures
# dismiss it the same way (POST /api/admin/first-run-wizard/complete); do it once here so every
# phase starts from a configured deployment. Idempotent; a failure is reported, not fatal.
fresh_stack_complete_first_run() {
    local base="http://localhost:${BACKEND_PORT:?unset: fresh_stack_up exports the offset ports; no guessing the live 5174}" token
    token="$(curl -fsS --max-time 30 -X POST "$base/api/auth/token" \
        -H 'Content-Type: application/x-www-form-urlencoded' \
        --data-urlencode "username=${SEED_EMAIL:-admin@example.com}" \
        --data-urlencode "password=${SEED_PASSWORD:-password}" 2>/dev/null |
        sed -n 's/.*"access_token"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p')"
    if [[ -z "$token" ]] || ! curl -fsS --max-time 30 -X POST "$base/api/admin/first-run-wizard/complete" \
        -H "Authorization: Bearer $token" >/dev/null 2>&1; then
        echo "warning: could not complete the first-run wizard; browser tests may be blocked by it" >&2
    fi
}

# ── Preflight ────────────────────────────────────────────────────────────────────────────────
# Cheap checks that turn "an hour into the gate, 76 tests errored" into "exit 3 in seconds,
# with the reason". Each check prints ONE line on failure and returns 1; none changes anything
# (nothing is cleared, killed or repaired). Every host-specific value comes from the
# environment (ports exported by fresh_stack_up, RELEASE_TEST_* knobs) or is derived.
#   RELEASE_TEST_MAX_LOAD        1-min load ceiling              default max(40, 1.5 x cores)
#   RELEASE_TEST_OS_MAX_SECONDS  create+delete index ceiling     default 5
#   RELEASE_TEST_LOADAVG_FILE    where to read load from         default /proc/loadavg

# fresh_stack_proc_in_run <pid>: 0 when the process carries this run's OT_PIPELINE_RUN_ID.
fresh_stack_proc_in_run() {
    [[ -n "${OT_PIPELINE_RUN_ID:-}" ]] || return 1
    tr '\0' '\n' <"${FRESH_STACK_PROC_ROOT:-/proc}/$1/environ" 2>/dev/null |
        grep -qxF "OT_PIPELINE_RUN_ID=${OT_PIPELINE_RUN_ID}"
}

# fresh_stack_check_no_competitors <name>: no other gate process, no other otfresh stack. Processes
# and stacks of this same pipeline run (OT_PIPELINE_RUN_ID, above) are siblings, not rivals.
fresh_stack_check_no_competitors() {
    local name="$1" pid ppid args busy="" other cur hops snapshot project
    local -A parent=()
    local -a lines=()
    # ONE snapshot carrying each process's parent. Transient forks (the subshells behind $(...),
    # <(...) and pipelines) show their parent's command line, so they look like a second
    # `release.sh test`, and they are gone by the time /proc could be asked who their parent was.
    snapshot="$(ps -eo pid=,ppid=,args= 2>/dev/null | grep -Ev " (rg|pgrep|grep) |bash -c" || true)"
    while read -r pid ppid args; do
        [[ "$pid" =~ ^[0-9]+$ ]] || continue
        parent[$pid]="$ppid"
        lines+=("$pid $args")
    done <<<"$snapshot"
    for entry in "${lines[@]}"; do
        pid="${entry%% *}"
        args="${entry#* }"
        # Ours: this shell, its ancestors, and anything descended from this shell.
        cur="$pid" hops=0
        while [[ "$cur" =~ ^[0-9]+$ && "$cur" -gt 1 && $hops -lt 64 ]]; do
            [[ "$cur" == "$$" ]] && continue 2
            cur="${parent[$cur]:-}"
            hops=$((hops + 1))
        done
        cur="$$" hops=0
        while [[ "$cur" =~ ^[0-9]+$ && "$cur" -gt 1 && $hops -lt 64 ]]; do
            [[ "$cur" == "$pid" ]] && continue 2
            cur="${parent[$cur]:-$(sed -n 's/^PPid:[[:space:]]*//p' "/proc/$cur/status" 2>/dev/null)}"
            hops=$((hops + 1))
        done
        # Only what a process RUNS decides: its program, wrapper and script are the first four words. Text further
        # along (a commit message, a search pattern, an editor argument) that names a gate script
        # is not a rival (2026-12-20: `git commit -m "... run-integration-tests.sh ..."` blocked `test`).
        read -r w1 w2 w3 w4 _ <<<"$args"
        args="$w1 $w2 $w3 $w4"
        case "$args" in
            # `release.sh build|scan|status|explain` may run beside `test`: test uses its own fresh
            # stack at offset ports and no built image. Any other release.sh subcommand (test,
            # rehearse, run, ...) is a rival for the host, and so is a direct gate script.
            *release.sh\ build\ * | *release.sh\ build | *release.sh\ scan\ * | *release.sh\ scan | \
                *release.sh\ status* | *release.sh\ explain*) ;;
            *release.sh* | *run-dev-tests.sh* | *run-integration-tests.sh* | *60-test.sh* | *65-rehearse.sh*)
                fresh_stack_proc_in_run "$pid" || busy+="${pid}(${args:0:90}) "
                ;;
        esac
    done
    if [[ -n "$busy" ]]; then
        echo "another gate process is running: $busy" >&2
        return 1
    fi
    other=""
    while read -r project; do
        [[ "$project" == otfresh-* && "$project" != "otfresh-${name}" ]] || continue
        fresh_stack_is_sibling "$project" || other+="${project} "
    done < <(docker ps --format '{{.Label "com.docker.compose.project"}}' 2>/dev/null | sort -u)
    if [[ -n "$other" ]]; then
        echo "another fresh stack is running: $other" >&2
        return 1
    fi
}

# fresh_stack_check_opensearch: scratch index round-trip is fast and no blocks are set.
fresh_stack_check_opensearch() {
    local base="http://127.0.0.1:${OPENSEARCH_PORT:?OPENSEARCH_PORT not exported}"
    local max="${RELEASE_TEST_OS_MAX_SECONDS:-5}" idx="zz_preflight_$$" t0 t1 body
    t0=$(date +%s.%N)
    if ! curl -sf --max-time 30 -XPUT "$base/$idx" >/dev/null ||
        ! curl -sf --max-time 30 -XDELETE "$base/$idx" >/dev/null; then
        echo "OpenSearch could not create+delete a scratch index (blocked or unhealthy)" >&2
        return 1
    fi
    t1=$(date +%s.%N)
    if python3 -c "import sys; sys.exit(0 if float('$t1')-float('$t0') <= float('$max') else 1)"; then :; else
        echo "OpenSearch create+delete index took more than ${max}s (slow storage?)" >&2
        return 1
    fi
    body="$(curl -sf --max-time 30 "$base/_cluster/settings?flat_settings=true" || true)"
    if ! BODY="$body" python3 - <<'PY'
import json, os, sys
try:
    s = json.loads(os.environ["BODY"])
except ValueError:
    print("OpenSearch _cluster/settings unreadable", file=sys.stderr); sys.exit(1)
bad = [k for scope in ("persistent", "transient") for k in s.get(scope, {}) if ".blocks." in k or k.startswith("cluster.blocks")]
if bad:
    print("OpenSearch has cluster block settings: " + ", ".join(bad), file=sys.stderr); sys.exit(1)
PY
    then return 1; fi
    body="$(curl -sf --max-time 30 "$base/_all/_settings?flat_settings=true&filter_path=*.settings.index.blocks*" || true)"
    if [[ "$body" == *read_only_allow_delete* && "$body" == *true* ]]; then
        echo "OpenSearch has indices with a read_only_allow_delete block (disk watermark?)" >&2
        return 1
    fi
}

# fresh_stack_check_volumes <name>: the fast volumes really are tmpfs, not network storage.
fresh_stack_check_volumes() {
    local name="$1" spec vol opts
    for spec in $(fresh_stack_fast_volumes); do
        vol="otfresh-${name}_${spec%%:*}"
        opts="$(docker volume inspect "$vol" --format '{{.Options}}' 2>/dev/null || true)"
        if [[ "$opts" != *type:tmpfs* ]]; then
            echo "volume $vol is not tmpfs (options: ${opts:-none}); compose did not adopt the fast volume" >&2
            return 1
        fi
    done
}

# fresh_stack_check_load: 1-minute load average below the ceiling.
#
# Under ot-pipeline (OT_PIPELINE_LEG set) the ceiling is advisory: /proc/loadavg also counts this
# run's own legs (a prep peaked at 90.8 against 72 with 1.2, scan and the smokes beside `test`),
# and the scheduler's browser load gate, which subtracts them, already decided when this leg
# started. A manual run keeps the ceiling; an unreadable load fails either way.
fresh_stack_check_load() {
    local cores="${RELEASE_TEST_CORES:-$(nproc 2>/dev/null || echo 1)}" file="${RELEASE_TEST_LOADAVG_FILE:-/proc/loadavg}" load max
    # 1.5 x cores, never below 40: the pipeline starts this stage beside the 16-worker backend suite.
    max="${RELEASE_TEST_MAX_LOAD:-$((cores * 3 / 2 > 40 ? cores * 3 / 2 : 40))}"
    load="$(cut -d' ' -f1 "$file" 2>/dev/null)"
    if [[ -z "$load" ]]; then
        echo "host 1-min load unknown (${file} unreadable)" >&2
        return 1
    fi
    if ! python3 -c "import sys; sys.exit(0 if float('$load') < float('$max') else 1)" 2>/dev/null; then
        if [[ -n "${OT_PIPELINE_LEG:-}" ]]; then
            echo "host 1-min load ${load} is not below ${max}: advisory under ot-pipeline (leg ${OT_PIPELINE_LEG}), whose load gate subtracts this run's own legs" >&2
            return 0
        fi
        echo "host 1-min load ${load} is not below ${max} (RELEASE_TEST_MAX_LOAD)" >&2
        return 1
    fi
}

# fresh_stack_check_gpu_capacity <name>: no card this stack uses holds more OpenTranscribe stacks
# than it has slots (scripts/lib/gpu-slots.sh: VRAM per engine slot, booked cards only, GPU 0 only
# with a relay booking). Two stacks' engines on one 12 GB card ran out of VRAM, so every upload of
# the 2026-12-02 run ended in `error` an hour in; that card has one slot, so a second stack on it
# is still refused, while a 48 GB card takes several. Runs after the stack is up: that is when its
# device requests exist. Only containers of an OpenTranscribe image count as holders; other
# software on the card is the slot formula's foreign memory. A `count: all` reservation is ignored
# on both sides (a release that still gave one to a stats worker; it loads no model). A card whose
# slots cannot be read, or that is not booked, refuses too (never read as "free").
# A holder whose engine runs the lazy profile (OT_ENGINE__GPU__PROFILE in its environment) is counted
# as lazy, so the A6000 takes two pinned stacks and a lazy third, never three pinned. A stack started
# for a lazy slot (FRESH_STACK_ENGINE_SLOT=lazy) whose engine did not get the lazy profile refuses.
fresh_stack_check_gpu_capacity() {
    local name="$1" rows holders card count lazy mine_lazy who rc why="" lazy_profile
    # shellcheck source=scripts/lib/gpu-slots.sh
    source "${REPO_ROOT:-.}/scripts/lib/gpu-slots.sh"
    lazy_profile="$(gpu_slots_lazy_profile)"
    rows="$(docker ps -q 2>/dev/null | xargs -r docker inspect --format \
        '{{index .Config.Labels "com.docker.compose.project"}}|{{.Config.Image}}|{{range .HostConfig.DeviceRequests}}{{if .DeviceIDs}}{{join .DeviceIDs ","}}{{else}}all{{end}}{{end}}|{{json .Config.Env}}' \
        2>/dev/null || true)"
    # One line per card this stack uses: <card> <holders> <lazy holders> <ours lazy 0|1> <projects>.
    holders="$(awk -F'|' -v ours="otfresh-${name}" -v lazyenv="\"OT_ENGINE__GPU__PROFILE=${lazy_profile}\"" '
        $3 == "" || $3 == "all" { next }
        $1 == ours || $2 ~ /opentranscribe/ {
            n = split($3, d, ",")
            is_lazy = index($4, lazyenv) > 0
            for (i = 1; i <= n; i++) {
                if (!((d[i], $1) in seen)) { seen[d[i], $1] = 1; cnt[d[i]]++; who[d[i]] = who[d[i]] $1 "," }
                if (is_lazy && !((d[i], $1) in lz)) { lz[d[i], $1] = 1; lazy[d[i]]++ }
                if ($1 == ours) { mine[d[i]] = 1; if (is_lazy) minelazy[d[i]] = 1 }
            }
        }
        END { for (c in mine) printf "%s %d %d %d %s\n", c, cnt[c], lazy[c], minelazy[c], who[c] }' <<<"$rows")"
    while read -r card count lazy mine_lazy who; do
        [[ -n "$card" ]] || continue
        if [[ "${FRESH_STACK_ENGINE_SLOT:-own}" == lazy && "$mine_lazy" != 1 ]]; then
            why+="GPU ${card}: this stack was started for a lazy slot but its engine does not run the lazy profile ${lazy_profile} (an .env value wins over the export?); "
        fi
        rc=0
        gpu_slots_check "$card" "$count" "$lazy" 2>/dev/null || rc=$?
        case "$rc" in
            0) ;;
            1) why+="GPU ${card} holds ${count} OpenTranscribe stacks, ${lazy} lazy (${who%,}), more than its $(gpu_slots_count "$card" 2>/dev/null || echo '?') slot(s) ($(gpu_slots_layout "$card" 2>/dev/null || echo '?')); " ;;
            3) why+="GPU ${card} is not usable for this run (not booked in OT_GPU_BOOKED, or GPU 0 without OT_GPU0_RELAY_REF); " ;;
            *) why+="GPU ${card}: its slots could not be read (nvidia-smi); " ;;
        esac
    done <<<"$holders"
    if [[ -n "$why" ]]; then
        echo "GPU capacity: ${why}- stop a stack first (./opentr.sh stop)" >&2
        return 1
    fi
}

# fresh_stack_preflight_before <name>: cheap, runs before the (long) stack build.
fresh_stack_preflight_before() {
    fresh_stack_check_no_competitors "$1" && fresh_stack_check_load
}

# fresh_stack_preflight_after <name>: runs once the stack is healthy, before the long phases.
fresh_stack_preflight_after() {
    fresh_stack_check_no_competitors "$1" &&
        fresh_stack_check_gpu_capacity "$1" &&
        fresh_stack_check_volumes "$1" &&
        fresh_stack_check_opensearch &&
        fresh_stack_check_load
}
