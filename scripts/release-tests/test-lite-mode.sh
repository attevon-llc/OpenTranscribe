#!/bin/bash
# Scenario C — lite-mode full pipeline rehearsal (mocked cloud ASR + mocked LLM).
#
# Where test-fresh-install.sh proves the one-liner install path and
# scripts/test/lite-smoke.sh proves lite/cpu-only TOPOLOGY (no GPU worker, no GPU
# memory resident), NEITHER exercises the lite deployment's actual pipeline:
# upload -> cloud ASR -> segments/speakers -> search -> chat. This scenario
# does, using the mocked Gladia stand-in (scripts/test/mock-asr-server.py) and the
# mocked LLM (scripts/test/mock-llm-server.py) so it needs no GPU, no vendor API
# key, and no network egress — see backend/tests/integration/
# test_lite_mode_mocked_providers.py (Phase 3 of this same effort), whose
# proven-correct request/response shapes this script reuses via
# lib/api-client.sh's ac_create_asr_config / ac_create_llm_config /
# ac_chat_completion helpers.
#
# REQUIRES the live deployment to be stopped first (./opentr.sh stop) — same
# constraint as test-fresh-install.sh, for the same reason (stock container
# names/ports via the one-liner's defaults).
#
# TEST_USE_GPU is hard-coded false: this scenario's entire point is the
# no-GPU lite deployment shape.
#
# ⚠️ SCOPE (REWRITTEN BY ISSUE #680 — the previous version of this block is now FALSE).
#
# This block used to say `--lite` was not a user-reachable deployment shape, resting on
# three facts. All three were changed by #680, in one place, and are now asserted in the
# positive by `test_lite_mode_is_reachable_by_a_shipped_deployment`
# (backend/tests/unit/test_compose_file_selection.py):
#
#   * `deploy/compose/docker-compose.lite.yml` IS in release-manifest.txt, so a real
#     `curl … setup-opentranscribe.sh | bash` install downloads it.
#   * `opentranscribe.sh:get_compose_files()` HAS a lite branch keyed on
#     DEPLOYMENT_MODE, so a production install can select it.
#   * `scripts/build/docker-build-push.sh all` builds the lite image, so a release publishes
#     `davidamacey/opentranscribe-backend-lite`.
#
# That change was not cosmetic: the full/CUDA image publishes an **amd64-only** manifest
# (no aarch64 CUDA torch wheel, no aarch64 onnxruntime-gpu wheel, no CUDA arm64
# engine image), so `arm64_deployment_preflight()` defaults an arm64 host to
# DEPLOYMENT_MODE=lite. Lite is the ONLY published deployment for that architecture.
#
# This scenario nonetheless still hand-builds its `docker compose -f ...` chain, which
# is now justified differently rather than not at all: it must pin ONE fixed chain
# regardless of the host, and a machine with a GPU would otherwise have the shipped
# selector add the GPU overlay — defeating the no-GPU shape this scenario exists to
# exercise. It is also the live positive case for
# `test_the_hand_built_bringup_detector_actually_fires`. Driving it through
# `DEPLOYMENT_MODE=lite FORCE_CPU_MODE=true ./opentranscribe.sh start` is now POSSIBLE
# and is the right follow-up — see the exemption entry in that same test module.
#
# Since v0.8.0 the Rust engine (`ot-engine`, a service of docker-compose.yml) serves
# diarization, speaker embeddings, search embeddings and redaction in every stack. Lite runs it
# with the cpu profile (no deploy/compose/docker-compose.engine-gpu.yml, so no GPU reservation); its weights
# come from `${MODEL_CACHE_DIR}/engine`, pre-seeded here from the shared model cache so the run
# is deterministic rather than depending on network access mid-rehearsal. The engine image is
# the CPU one, built locally from the code under test (scripts/engine/engine-image-build.sh --component
# engine-lite) and tagged davidamacey/opentranscribe-engine-lite:$LOCAL_IMAGE_TAG, which
# deploy/compose/docker-compose.lite.yml's ot-engine names (${OT_IMAGE_TAG}).
# This does NOT make lite shippable; it is still reachable only from here and from opentr.sh.
#
# Idempotent: phases are tracked under $TEST_ROOT/.phase/<phase>.done so
# re-running picks up where it left off. Pass --force to clear them.
#
# Exit codes — the contract scripts/release/release.sh and scripts/test/test-matrix.sh share:
#   0 every assertion PASSed · 1 an assertion FAILed or a guardrail refused ·
#   2 misuse (unknown argument) · 4 operator abort (declined the I UNDERSTAND prompt)
# Preconditions that a real operator can clear (live containers up, ports bound, disk
# space) currently exit 1 rather than the contract's 3 — see gr_die in lib/guardrails.sh.

set -euo pipefail

# ─── Locate library ─────────────────────────────────────────────────────────
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LIB_DIR="$SCRIPT_DIR/lib"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

# ─── Tunables (overridable via env) ─────────────────────────────────────────
TEST_SCENARIO="lite-mode"
TEST_PROJECT_NAME="${TEST_PROJECT_NAME:-ot-reltest-lite}"
# Also the compose project (the scenario .env carries it as COMPOSE_PROJECT_NAME into the
# generated .env) — export it here too so compose-project.sh's compose_project_name()
# scopes every `docker ps` lookup below to THIS rehearsal's stack, never whatever
# unrelated stack (e.g. the live dev one) happens to be running on the same host.
export COMPOSE_PROJECT_NAME="$TEST_PROJECT_NAME"
TEST_ROOT_DEFAULTED=0
[[ -n "${TEST_ROOT:-}" ]] || TEST_ROOT_DEFAULTED=1
# shellcheck source=lib/test-runs-dir.sh
source "$LIB_DIR/test-runs-dir.sh"
TEST_ROOT="${TEST_ROOT:-$OT_TEST_RUNS_DIR/${TEST_PROJECT_NAME}-$(date +%Y%m%d-%H%M%S)}"
TEST_LABEL="com.opentranscribe.release-test=${TEST_SCENARIO}"

TO_BRANCH="${TO_BRANCH:-master}"
LOCAL_IMAGE_TAG="${LOCAL_IMAGE_TAG:-}"

# Always CPU-only — this scenario's whole point is the no-GPU lite topology.
TEST_USE_GPU=false
TEST_GPU_DEVICE_ID="${TEST_GPU_DEVICE_ID:-1}"
export TEST_USE_GPU TEST_GPU_DEVICE_ID

TEST_FRONTEND_PORT="${FRONTEND_PORT:-5173}"
TEST_BACKEND_PORT="${BACKEND_PORT:-5174}"
TEST_FLOWER_PORT="${FLOWER_PORT:-5175}"
TEST_POSTGRES_PORT="${POSTGRES_PORT:-5176}"
TEST_REDIS_PORT="${REDIS_PORT:-5177}"
TEST_MINIO_PORT="${MINIO_PORT:-5178}"
TEST_MINIO_CONSOLE_PORT="${MINIO_CONSOLE_PORT:-5179}"
TEST_OPENSEARCH_PORT="${OPENSEARCH_PORT:-5180}"
TEST_MOCK_ASR_PORT="${MOCK_ASR_PORT:-5198}"
TEST_MOCK_LLM_PORT="${MOCK_LLM_PORT:-5199}"
TEST_PORTS="$TEST_FRONTEND_PORT $TEST_BACKEND_PORT $TEST_FLOWER_PORT $TEST_POSTGRES_PORT $TEST_REDIS_PORT $TEST_MINIO_PORT $TEST_MINIO_CONSOLE_PORT $TEST_OPENSEARCH_PORT $TEST_MOCK_ASR_PORT $TEST_MOCK_LLM_PORT"

TEST_ADMIN_EMAIL="${TEST_ADMIN_EMAIL:-admin@example.com}"
TEST_ADMIN_PASSWORD="${TEST_ADMIN_PASSWORD:-password}"

# Small real WAV from test_lite_mode_mocked_providers.py: 7 canned segments, 2 speakers.
TEST_SAMPLE_WAV="$REPO_ROOT/backend/tests/fixtures/media/sample_short.wav"

DO_CLEANUP=0
DO_FORCE=0

# ─── Argument parsing ───────────────────────────────────────────────────────
while (( $# > 0 )); do
    case "$1" in
        --cleanup)   DO_CLEANUP=1 ;;
        --force)     DO_FORCE=1 ;;
        --yes)       export OT_RELEASE_TEST_YES=1 ;;
        --help|-h)
            cat <<EOF
Usage: $0 [--cleanup] [--force] [--yes]

Prerequisite: stop the live deployment first with \`./opentr.sh stop\`.
After the test, restart it with \`./opentr.sh start dev\` (or whichever
mode you were using).

Env:
  TEST_PROJECT_NAME      default ot-reltest-lite  (used as label namespace)
  TEST_ROOT              default $OT_TEST_RUNS_DIR/<name>-<ts>
  TO_BRANCH               default master  (branch the one-liner pulls files from)
  LOCAL_IMAGE_TAG         default from VERSION file
EOF
            exit 0
            ;;
        *) echo "unknown arg: $1" >&2; exit 2 ;;
    esac
    shift
done

export TEST_SCENARIO TEST_PROJECT_NAME TEST_ROOT TEST_LABEL
export TEST_FRONTEND_PORT TEST_BACKEND_PORT TEST_FLOWER_PORT TEST_POSTGRES_PORT \
       TEST_REDIS_PORT TEST_MINIO_PORT TEST_MINIO_CONSOLE_PORT TEST_OPENSEARCH_PORT \
       TEST_MOCK_ASR_PORT TEST_MOCK_LLM_PORT TEST_PORTS

# ─── Source library ─────────────────────────────────────────────────────────
# shellcheck source=lib/guardrails.sh
source "$LIB_DIR/guardrails.sh"
# shellcheck source=lib/demo-leg.sh
source "$LIB_DIR/demo-leg.sh"
# shellcheck source=lib/compose-patch.sh
source "$LIB_DIR/compose-patch.sh"
# shellcheck source=lib/api-client.sh
source "$LIB_DIR/api-client.sh"
# shellcheck source=lib/assertions.sh
source "$LIB_DIR/assertions.sh"
# shellcheck source=lib/versions.sh
source "$LIB_DIR/versions.sh"
# shellcheck source=lib/install-source.sh
source "$LIB_DIR/install-source.sh"
# shellcheck source=lib/test-secrets.sh
source "$LIB_DIR/test-secrets.sh"
# shellcheck source=lib/model-cache.sh
source "$LIB_DIR/model-cache.sh"
# shellcheck source=lib/feature-checks.sh
source "$LIB_DIR/feature-checks.sh"
# shellcheck source=../lib/compose-project.sh
source "$REPO_ROOT/scripts/lib/compose-project.sh"

if [[ -z "$LOCAL_IMAGE_TAG" ]]; then
    LOCAL_IMAGE_TAG="$(ver_to_version)"
fi
LOCAL_IMAGE_TAG="$(ver_normalize "$LOCAL_IMAGE_TAG")"
export OT_TEST_IMAGE_TAG="$LOCAL_IMAGE_TAG"
gr_log "version under test: $LOCAL_IMAGE_TAG"

# ─── Cleanup mode ───────────────────────────────────────────────────────────
if (( DO_CLEANUP == 1 )); then
    gr_log "cleanup requested"
    gr_cleanup "$TEST_ROOT_DEFAULTED"
    exit 0
fi

# ─── Phase tracking ─────────────────────────────────────────────────────────
PHASE_DIR="$TEST_ROOT/.phase"
# Every assertion verdict is also written here so the summary phase counts the whole run, not
# just the phases this process executed (lib/assertions.sh). --force starts the count over.
mkdir -p "$PHASE_DIR"
TEST_ASSERT_LEDGER="$PHASE_DIR/assertions.ledger"
export TEST_ASSERT_LEDGER
(( DO_FORCE == 0 )) || rm -f "$TEST_ASSERT_LEDGER"
phase_done()  { mkdir -p "$PHASE_DIR"; touch "$PHASE_DIR/$1.done"; echo "phase $1 done duration_s=$(( SECONDS - ${PHASE_T0:-$SECONDS} ))"; }
phase_check() { [[ -f "$PHASE_DIR/$1.done" && $DO_FORCE -eq 0 ]]; }
phase()       { local n="$1"; shift
                if phase_check "$n"; then
                    echo -e "\033[0;33m[skip]\033[0m phase $n already complete"
                    return
                fi
                echo -e "\n\033[1;34m═══ phase $n ═══\033[0m $(date -u +%FT%TZ)"; PHASE_T0=$SECONDS
                "$@"
                phase_done "$n"
              }

# ─── Helpers ────────────────────────────────────────────────────────────────
ensure_secrets_file() {
    # The release under test needs no Hugging Face token (every engine model set is ungated); the
    # file only carries the optional LLM keys. Read from this checkout or the main one, never created.
    if ! ts_load_secrets; then
        gr_warn "no scripts/release-tests/.env.test-secrets in this or the main checkout: LLM checks will skip"
    fi
}

# Names are DERIVED from docker-compose.yml's container_name: set (gr_colliding_container_names), not a
# `^opentranscribe-` prefix: the unrelated `opentranscribe-homepage` site (own project, port 8300) matched the
# prefix and refused all three v0.6.0 rehearsal scenarios, and the stopped-container sweep would have `docker rm`'d it.
ensure_live_deployment_stopped() {
    local running
    running=$(gr_colliding_container_names "" || true)
    if [[ -n "$running" ]]; then
        gr_die "live deployment is still running:
$running

Stop it first with: ./opentr.sh stop
(this preserves all data — postgres bind mount, NAS minio, named volumes)"
    fi
    local stopped
    stopped=$(gr_colliding_container_names "-a" || true)
    if [[ -n "$stopped" ]]; then
        gr_warn "removing stopped (already-down) live containers to free names: $stopped"
        docker rm $stopped >/dev/null
    fi
    gr_ok "no opentranscribe-* containers exist; safe to start the test stack"
}

# ─── Phase implementations ──────────────────────────────────────────────────

phase_00_preflight() {
    ensure_secrets_file
    gr_preflight
    ensure_live_deployment_stopped
    [[ -f "$TEST_SAMPLE_WAV" ]] || gr_die "test fixture missing: $TEST_SAMPLE_WAV"
}

phase_01_build_lite_images() {
    [[ -f "$REPO_ROOT/backend/Dockerfile.lite" ]] || gr_die "backend/Dockerfile.lite not found"

    if docker image inspect "davidamacey/opentranscribe-backend-lite:${LOCAL_IMAGE_TAG}" >/dev/null 2>&1; then
        gr_ok "backend-lite image already present"
    else
        gr_log "building lite backend image (no CUDA/faster-whisper; carries the ONNX export toolchain)"
        docker build \
            -t "davidamacey/opentranscribe-backend-lite:${LOCAL_IMAGE_TAG}" --label "$GR_REVISION_LABEL" \
            -f "$REPO_ROOT/backend/Dockerfile.lite" \
            "$REPO_ROOT/backend"
    fi
    if docker image inspect "davidamacey/opentranscribe-frontend:${LOCAL_IMAGE_TAG}" >/dev/null 2>&1; then
        gr_ok "frontend image already present"
    else
        gr_log "building prod frontend image"
        docker build \
            -t "davidamacey/opentranscribe-frontend:${LOCAL_IMAGE_TAG}" --label "$GR_REVISION_LABEL" \
            -f "$REPO_ROOT/frontend/Dockerfile.prod" \
            "$REPO_ROOT/frontend"
    fi
    # Lite runs the CPU engine image, opentranscribe-engine-lite (deploy/compose/docker-compose.lite.yml's
    # ot-engine), not the CUDA one: checking or building opentranscribe-engine here rehearsed an
    # image the lite stack never starts.
    if docker image inspect "davidamacey/opentranscribe-engine-lite:${LOCAL_IMAGE_TAG}" >/dev/null 2>&1; then
        gr_ok "engine-lite image already present"
    else
        gr_log "building the CPU engine image (engine-lite)"
        "$REPO_ROOT/scripts/engine/engine-image-build.sh" --component engine-lite \
            --tag "davidamacey/opentranscribe-engine-lite:${LOCAL_IMAGE_TAG}" -- --label "$GR_REVISION_LABEL"
    fi
    docker image inspect "davidamacey/opentranscribe-backend-lite:${LOCAL_IMAGE_TAG}" \
        --format 'backend-lite digest: {{.Id}}' | tee "$TEST_ROOT/image-digests.txt"
    docker image inspect "davidamacey/opentranscribe-frontend:${LOCAL_IMAGE_TAG}" \
        --format 'frontend digest: {{.Id}}' | tee -a "$TEST_ROOT/image-digests.txt"
    docker image inspect "davidamacey/opentranscribe-engine-lite:${LOCAL_IMAGE_TAG}" \
        --format 'engine-lite digest: {{.Id}}' | tee -a "$TEST_ROOT/image-digests.txt"
    gr_assert_release_images_are_the_code_under_test "$LOCAL_IMAGE_TAG" backend-lite frontend engine-lite
}

phase_02_run_one_liner() {
    # setup-opentranscribe.sh has no lite-specific mode — it installs the
    # standard prod layout. Phase 03 layers the lite + mock overlays onto
    # that install directory afterward, the same way fresh-install's phase 03
    # patches in the locally-built image tag.
    local install_dir="$TEST_ROOT/install"
    mkdir -p "$install_dir"
    pushd "$install_dir" >/dev/null

    local ref_env=() installer
    is_one_liner_ref_env ref_env
    installer="$(is_one_liner_script)" || gr_die "no installer to run"
    gr_log "running setup-opentranscribe.sh for $(is_one_liner_describe) in unattended mode"
    env "${ref_env[@]}" \
        OPENTRANSCRIBE_UNATTENDED=1 \
        bash "$installer" || gr_die "one-liner failed"

    popd >/dev/null
    # A versioned install pulls :<version>; a published tag of that name would replace the local build.
    gr_assert_release_images_are_the_code_under_test "$LOCAL_IMAGE_TAG" backend-lite frontend engine-lite
}

phase_03_pin_and_layer_overlays() {
    local target="$TEST_ROOT/install/opentranscribe"
    [[ -d "$target" ]] || target="$TEST_ROOT/install"
    [[ -f "$target/deploy/compose/docker-compose.prod.yml" ]] || gr_die "no deploy/compose/docker-compose.prod.yml under $target"

    cp "$target/deploy/compose/docker-compose.prod.yml" "$target/docker-compose.prod.yml.bak"
    cp "$target/docker-compose.yml" "$target/docker-compose.yml.bak"

    cp_force_pull_policy "$target/deploy/compose/docker-compose.prod.yml" never
    cp_inject_labels_all "$target" "$TEST_LABEL"
    # Frontend and the workers not overridden by deploy/compose/docker-compose.lite.yml still
    # come from deploy/compose/docker-compose.prod.yml, so pin those too.
    cp_pin_image_tag "$target/deploy/compose/docker-compose.prod.yml" frontend "$LOCAL_IMAGE_TAG"
    for svc in celery-worker celery-beat flower ot-engine; do
        cp_pin_image_tag "$target/deploy/compose/docker-compose.prod.yml" "$svc" "$LOCAL_IMAGE_TAG" 2>/dev/null || true
    done

    # Copy the lite + mock overlays (and the scripts/fixtures they bind-mount)
    # into the install dir so the compose chain below can reference them with
    # the same relative paths used everywhere else in this repo.
    mkdir -p "$target/deploy/compose/dev"
    cp "$REPO_ROOT/deploy/compose/docker-compose.lite.yml" "$target/deploy/compose/docker-compose.lite.yml"
    cp "$REPO_ROOT/deploy/compose/dev/docker-compose.mock-asr.yml" "$target/deploy/compose/dev/docker-compose.mock-asr.yml"
    cp "$REPO_ROOT/deploy/compose/dev/docker-compose.mock-llm.yml" "$target/deploy/compose/dev/docker-compose.mock-llm.yml"
    mkdir -p "$target/scripts" "$target/backend/tests/fixtures/media"
    cp "$REPO_ROOT/scripts/test/mock-asr-server.py" "$target/scripts/test/mock-asr-server.py"
    cp "$REPO_ROOT/scripts/test/mock-llm-server.py" "$target/scripts/test/mock-llm-server.py"
    cp "$REPO_ROOT/backend/tests/fixtures/media/sample_transcript.json" \
        "$target/backend/tests/fixtures/media/sample_transcript.json"

    # Pin the locally-built lite image explicitly (deploy/compose/docker-compose.lite.yml
    # defaults to :latest via BACKEND_LITE_IMAGE, which is never what a
    # release rehearsal should trust).
    {
        echo ""
        echo "BACKEND_LITE_IMAGE=davidamacey/opentranscribe-backend-lite:${LOCAL_IMAGE_TAG}"
        echo "PULL_POLICY=never"
    } >> "$target/.env"

    # deploy/compose/dev/docker-compose.mock-asr.yml (as of Phase 3) already sets
    # GLADIA_API_BASE_URL: http://mock-asr:5198 directly on the backend and
    # celery-cloud-asr-worker services in the compose file itself — the app
    # never reads a .env value of the same name because
    # GladiaProvider._base resolves it at construction time regardless of
    # source, so a duplicate .env entry would be redundant, not additive.
    # Verified by reading deploy/compose/dev/docker-compose.mock-asr.yml rather than assumed.
    if ! grep -q 'GLADIA_API_BASE_URL:' "$target/deploy/compose/dev/docker-compose.mock-asr.yml"; then
        gr_die "deploy/compose/dev/docker-compose.mock-asr.yml no longer sets GLADIA_API_BASE_URL directly — .env now needs the override"
    fi
    gr_ok "GLADIA_API_BASE_URL is set by deploy/compose/dev/docker-compose.mock-asr.yml; no .env write needed"

    # Model cache: lite mode still runs the engine locally (search embeddings, diarization),
    # so seed those trees only (see mc_seed_cache in lib/model-cache.sh).
    # engine (v0.8.0): the pinned model sets under ${MODEL_CACHE_DIR}/engine. Seeded from the
    # shared cache below if present; otherwise the engine never becomes ready and
    # ac_wait_for_engine_ready / phase_06b report it rather than silently passing.
    local model_cache_dir
    model_cache_dir=$(awk -F= '/^MODEL_CACHE_DIR=/{print $2; exit}' "$target/.env")
    [[ -z "$model_cache_dir" || "$model_cache_dir" == "./models" ]] && model_cache_dir="$target/models"
    [[ "$model_cache_dir" != /* ]] && model_cache_dir="$target/${model_cache_dir#./}"
    # Every directory compose bind-mounts, not just the three seeded below. This scenario hand-builds
    # its `docker compose up` instead of going through `opentranscribe.sh start` (which pre-creates
    # and chowns them), so any missing one was created ROOT-owned by dockerd and the CPU worker's
    # speaker-attribute task died with PermissionError on ~/.cache/huggingface (v0.6.0 rehearsal).
    mkdir -p "$model_cache_dir"/{huggingface,nltk_data,password-blocklist,engine}

    local shared_cache="$OT_SHARED_MODEL_CACHE"
    if [[ -d "$shared_cache" && -f "$shared_cache/.seeded-from-live" ]]; then
        # Repair the SHARED cache first — see the same call in test-fresh-install.sh.
        mc_topup_from_live "$(mc_live_cache_dir)" "$shared_cache" engine
        gr_log "seeding engine model cache from shared cache …"
        mc_seed_cache "$shared_cache" "$model_cache_dir" engine
        gr_ok "model cache seeded from $shared_cache"
    else
        gr_warn "shared model cache not found at $shared_cache — the engine will not be ready until its models are provisioned"
    fi
    # Fail fast, before `up`: phase 07's engine wait would otherwise spend its whole budget.
    mc_require_engine_models "$model_cache_dir"

    docker run --rm -v "$model_cache_dir:/m" busybox sh -c \
        "$(mc_scoped_chown_script /m u+w)" >/dev/null 2>&1 || \
        gr_warn "could not chown $model_cache_dir to 1000:999 (model downloads may fail)"

    local env_file="$target/.env"
    for kv in "INITIAL_ADMIN_EMAIL=$TEST_ADMIN_EMAIL" "INITIAL_ADMIN_PASSWORD=$TEST_ADMIN_PASSWORD" \
              "MOCK_ASR_PORT=$TEST_MOCK_ASR_PORT" "MOCK_LLM_PORT=$TEST_MOCK_LLM_PORT"; do
        local key="${kv%%=*}"
        if grep -q "^${key}=" "$env_file"; then
            sed -i "s|^${key}=.*|${kv}|" "$env_file"
        else
            echo "$kv" >> "$env_file"
        fi
    done
    gr_ok "bootstrap admin credential + mock ports set in .env"
}

phase_04_start_stack() {
    local target="$TEST_ROOT/install/opentranscribe"
    [[ -d "$target" ]] || target="$TEST_ROOT/install"
    pushd "$target" >/dev/null
    # The one bring-up in this directory that does NOT go through
    # `./opentranscribe.sh start`, and the header explains why: no shipped command can
    # select deploy/compose/docker-compose.lite.yml (absent from release-manifest.txt, no branch in
    # get_compose_files()). Scenarios A and B were converted; this one cannot be until
    # lite becomes a real shipped mode. Do not "fix" it by copying their pattern — you
    # would be asking opentranscribe.sh for a chain it has no way to produce.
    # `up` fails when the engine's internal secret file is missing; opentranscribe.sh creates it
    # for the shipped commands, so this hand-built bring-up must too (same helper opentr.sh uses).
    # shellcheck source=../lib/engine-overlay.sh
    source "$REPO_ROOT/scripts/lib/engine-overlay.sh"
    engine_ensure_secret "$target/secrets/ot_engine_internal_secret"
    gr_log "docker compose up -d (base + prod + lite + mock-asr + mock-llm, CPU-only, engine on the cpu profile)"
    docker compose -p "$TEST_PROJECT_NAME" \
        -f docker-compose.yml -f deploy/compose/docker-compose.prod.yml \
        -f deploy/compose/docker-compose.lite.yml \
        -f deploy/compose/dev/docker-compose.mock-asr.yml -f deploy/compose/dev/docker-compose.mock-llm.yml \
        up -d
    popd >/dev/null
}

phase_05_wait_for_health() {
    API_BASE="http://localhost:${TEST_BACKEND_PORT}/api"
    export API_BASE
    ac_wait_for_health 600
}

phase_06_topology_check() {
    local report="$TEST_ROOT/topology.txt"
    : > "$report"

    local verdict_json
    if verdict_json=$("$REPO_ROOT/scripts/test/lite-smoke.sh" --project "$TEST_PROJECT_NAME" --json 2>&1); then
        echo "lite-smoke.sh: PASS" | tee -a "$report"
        echo "$verdict_json" >> "$report"
    else
        local exit_code=$?
        if [[ $exit_code -eq 4 ]]; then
            echo "lite-smoke.sh: NOT MEASURED (exit 4) — treated as a failed precondition, never a pass" | tee -a "$report"
            gr_die "lite-smoke.sh reported NOT MEASURED — cannot certify lite topology: $verdict_json"
        else
            echo "lite-smoke.sh: FAIL (exit $exit_code)" | tee -a "$report"
            gr_die "lite-smoke.sh topology check failed: $verdict_json"
        fi
    fi

    local backend_image
    backend_image=$(docker inspect "$(gr_service_container backend)" --format '{{.Config.Image}}' 2>/dev/null || echo "")
    [[ "$backend_image" == *-lite* ]] || gr_die "backend image '$backend_image' does not contain '-lite' — lite overlay did not take effect"
    echo "backend image: $backend_image" | tee -a "$report"

    local gpu_worker
    gpu_worker=$(docker ps --format '{{.Names}}' \
        --filter "label=com.docker.compose.project=$(compose_project_name)" \
        --filter 'label=com.docker.compose.service=celery-worker-gpu' || true)
    [[ -z "$gpu_worker" ]] || gr_die "GPU worker container present ($gpu_worker) in a lite-mode rehearsal"
    echo "no GPU worker container: confirmed" | tee -a "$report"
}

phase_06b_engine_check() {
    # v0.8.0: prove lite's diarization and embeddings come from the engine running on the CPU
    # profile with no GPU reservation, by ROUTING (container image, profile, device requests),
    # never by asserting a package is absent.
    local report="$TEST_ROOT/topology.txt"

    local engine_name stopped=""
    engine_name="$(overlay_container_name ot-engine)"
    if [[ -z "$engine_name" ]]; then
        # overlay_container_name lists RUNNING containers only. Rehearsal run 2 reported "no
        # ot-engine container found" for an engine compose had created and started: it had
        # stopped (or was restarting) by this phase. Say which, with its log, before dying.
        stopped="$(docker ps -a --filter "label=com.docker.compose.project=$(compose_project_name)" \
            --filter 'label=com.docker.compose.service=ot-engine' --format '{{.Names}}' 2>/dev/null)" || stopped=""
        stopped="${stopped%%$'\n'*}"
        [[ -n "$stopped" ]] || gr_die "no ot-engine container found in project $(compose_project_name) — the engine is part of every stack and did not start"
        docker logs --tail 60 "$stopped" 2>&1 | sed 's/^/    /' >&2 || true
        gr_die "ot-engine container $stopped is not running ($(docker inspect "$stopped" \
            --format 'state={{.State.Status}} exit={{.State.ExitCode}} restarts={{.RestartCount}} error={{.State.Error}}' 2>/dev/null)) — its last log lines are above"
    fi

    local engine_image
    engine_image=$(docker inspect "$engine_name" --format '{{.Config.Image}}' 2>/dev/null || echo "")
    [[ "$engine_image" == *"opentranscribe-engine-lite:${LOCAL_IMAGE_TAG}" ]] \
        || gr_die "engine image '$engine_image' is not the locally built opentranscribe-engine-lite:${LOCAL_IMAGE_TAG}"
    echo "engine image: $engine_image" | tee -a "$report"

    local profile
    profile=$(docker exec "$engine_name" printenv OT_ENGINE__GPU__PROFILE 2>/dev/null || echo "__unreadable__")
    [[ "$profile" == "cpu" ]] \
        || gr_die "engine GPU profile is '$profile', not 'cpu' — lite must never run the engine on a GPU"
    echo "engine GPU profile is cpu: confirmed" | tee -a "$report"

    local device_requests
    device_requests=$(docker inspect "$engine_name" --format '{{json .HostConfig.DeviceRequests}}' 2>/dev/null || echo "__unreadable__")
    [[ "$device_requests" == "null" || "$device_requests" == "[]" ]] \
        || gr_die "engine container carries a device reservation ($device_requests) in a lite-mode rehearsal"
    echo "engine has no GPU device reservation: confirmed" | tee -a "$report"

    # Readiness is ac_wait_for_engine_ready's job (phase 07 asserts it before any upload); here
    # only that the process serves, bounded by the compose healthcheck's own window.
    docker exec "$engine_name" ot-engine healthcheck >/dev/null 2>&1 \
        || gr_die "ot-engine healthcheck failed in $engine_name"
    echo "ot-engine healthcheck: confirmed" | tee -a "$report"

    local cpu_worker_name
    cpu_worker_name=$(overlay_container_name celery-cpu-worker)
    [[ -n "$cpu_worker_name" ]] || gr_die "celery-cpu-worker container not found — cannot check that lite is CPU-only"

    # What lite has to satisfy: it is CPU-only (that is what "lite" means — issue #680's
    # capability invariant). Since v0.8.0 the backend carries no ML framework at all, so the
    # invariant is "torch is ABSENT", the same rule as 85-smoke.sh's assert_no_torch: the old
    # `import torch; torch.version.cuda` probe fails on every correct image (rehearsal run 4).
    # find_spec does not import the package, so a half-installed torch cannot crash the probe
    # into a false "absent"; the TORCH: sentinel and the exit status keep "could not run" apart
    # from "absent".
    local probe_out probe_rc=0 torch_line
    probe_out=$(docker exec "$cpu_worker_name" python3 -c \
        'import importlib.util as u; print("TORCH:" + ("present" if u.find_spec("torch") else "absent"))' \
        2>/dev/null) || probe_rc=$?
    torch_line=$(printf '%s\n' "$probe_out" | grep '^TORCH:' | tail -n 1) || true
    if ((probe_rc != 0)) || [[ -z "$torch_line" ]]; then
        gr_die "could not probe celery-cpu-worker for torch (rc=${probe_rc}) — this is COULD NOT CHECK, not 'CPU-only confirmed'"
    fi
    [[ "${torch_line#TORCH:}" == "absent" ]] \
        || gr_die "torch is importable in the lite celery-cpu-worker — a requirements file reintroduced an ML framework (issue #680)"
    echo "lite backend carries no ML framework (torch is absent): confirmed" | tee -a "$report"
}

#: How long to wait for a recreated mock-asr to report healthy. Its healthcheck is
#: `interval: 10s` (deploy/compose/dev/docker-compose.mock-asr.yml), so 30 s is three probes — generous for a
#: stdlib HTTP server, and bounded so a genuinely broken container fails here by name rather
#: than as a confusing assertion failure three steps later.
LM_MOCK_ASR_HEALTHY_TIMEOUT_S="${LM_MOCK_ASR_HEALTHY_TIMEOUT_S:-30}"
LM_MOCK_ASR_POLL_S="${LM_MOCK_ASR_POLL_S:-1}"

# Wait for the mock-asr container to report healthy after a --force-recreate.
#
# Replaces a bare `sleep 3` at the first recreate and NOTHING AT ALL at the second. Both are
# the shape backend/tests/CLAUDE.md calls out: a fixed budget calibrated on an idle machine,
# when the rehearsal IS the load. The container already declares a healthcheck; poll that
# rather than guessing, and say so out loud if it never arrives.
_lm_wait_for_mock_asr_healthy() {
    local name="${MOCK_ASR_CONTAINER_NAME:-opentranscribe-mock-asr}"
    local deadline=$(( $(date +%s) + LM_MOCK_ASR_HEALTHY_TIMEOUT_S ))
    local state=""
    while (( $(date +%s) < deadline )); do
        state="$(docker inspect --format '{{.State.Health.Status}}' "$name" 2>/dev/null || echo "")"
        if [[ "$state" == "healthy" ]]; then
            return 0
        fi
        sleep "$LM_MOCK_ASR_POLL_S"
    done
    # Non-fatal on purpose, like the rest of this phase's degradations: the assertions below
    # report their own verdict, and a hard die here would replace a specific failure with a
    # generic one. But it must not be silent — an unhealthy mock is the likeliest cause of
    # whatever fails next.
    gr_warn "$name did not report healthy within ${LM_MOCK_ASR_HEALTHY_TIMEOUT_S}s (last state: '${state:-unknown}') — the assertions after this may fail for that reason"
    return 0
}

phase_07_pipeline_assertions() {
    API_BASE="http://localhost:${TEST_BACKEND_PORT}/api"
    export API_BASE
    TEST_REPORT_FILE="$TEST_ROOT/REPORT.md"
    export TEST_REPORT_FILE
    # A resumed run must not erase the verdicts already recorded (see test-fresh-install.sh).
    if [[ ! -s "$TEST_REPORT_FILE" ]] || (( DO_FORCE != 0 )); then
        : > "$TEST_REPORT_FILE"
        {
            echo "# Release Test Report — $TEST_SCENARIO"
            echo ""
            echo "- Project: $TEST_PROJECT_NAME"
            echo "- Test root: $TEST_ROOT"
            echo "- Branch: $TO_BRANCH"
            echo "- Image tag: $LOCAL_IMAGE_TAG (local build)"
            echo "- Started: $(date -Iseconds)"
            echo ""
            echo "| Status | Assertion | Detail |"
            echo "|---|---|---|"
        } >> "$TEST_REPORT_FILE"
    fi

    ac_login "$TEST_ADMIN_EMAIL" "$TEST_ADMIN_PASSWORD"
    # Engine READY before any upload: it produces the embeddings, and a file indexed before it
    # serves keeps text-only chunks by design (#625/#626, operator re-embed), which
    # fc_check_neural_index would then judge. Lite runs the engine on the cpu profile. Budget:
    # ENGINE_READY_TIMEOUT_S (lib/api-client.sh).
    local engine_sets_verified=0
    engine_sets_verified=$(ac_wait_for_engine_ready) || true
    as_assert_ge "ot-engine ready, model sets verified (neural search active)" "$engine_sets_verified" 1

    local fe_code
    fe_code=$(curl -o /dev/null -s -w '%{http_code}' "http://localhost:${TEST_FRONTEND_PORT}/")
    as_assert_http "frontend GET /" 200 "$fe_code"

    local api_code docs_enabled
    # python-dotenv, not grep/cut (issue #590).
    docs_enabled=$(python3 "$SCRIPT_DIR/../lib/env_reader.py" \
        "$TEST_ROOT/install/opentranscribe/.env" ENABLE_API_DOCS \
        | tr '[:upper:]' '[:lower:]' || true)
    api_code=$(curl -o /dev/null -s -w '%{http_code}' "http://localhost:${TEST_BACKEND_PORT}/api/docs")
    if [[ "$docs_enabled" == "true" || "$docs_enabled" == "1" || "$docs_enabled" == "yes" ]]; then
        as_assert_http "backend GET /api/docs (ENABLE_API_DOCS opted in)" 200 "$api_code"
    else
        as_assert_http "backend /api/docs NOT exposed by default (hardened)" 404 "$api_code"
    fi

    # ASR config: register the mock Gladia stand-in as an active provider.
    local asr_config_uuid=""
    if asr_config_uuid=$(ac_create_asr_config gladia "http://mock-asr:5198" "mock-key-not-secret" "lite-rehearsal-asr"); then
        as_record PASS "ASR config created (provider=gladia, mocked base_url)"
    else
        as_record FAIL "ASR config creation"
    fi

    local file_uuid=""
    if [[ -n "$asr_config_uuid" ]]; then
        if file_uuid=$(ac_upload_file "$TEST_SAMPLE_WAV"); then
            as_record PASS "upload accepted: $(basename "$TEST_SAMPLE_WAV") (uuid=$file_uuid)"
        else
            as_record FAIL "upload $(basename "$TEST_SAMPLE_WAV")"
        fi
    fi

    if [[ -n "$file_uuid" ]]; then
        if ac_wait_for_file_status "$file_uuid" 600; then
            as_record PASS "transcription completed for file $file_uuid"

            # sample_short.wav through the mocked Gladia server always produces
            # the canned transcript proven in test_lite_mode_mocked_providers.py:
            # 7 segments, 2 speakers, "Zylofenix" present verbatim.
            local segments_json seg_count speaker_labels transcript_text
            segments_json=$(ac_get_segments "$file_uuid")
            seg_count=$(echo "$segments_json" | python3 -c 'import sys,json; d=json.load(sys.stdin); print(len(d.get("transcript_segments") or d.get("segments") or []))' 2>/dev/null || echo 0)
            as_assert_eq "segment count matches the canned mock transcript" "7" "$seg_count"

            transcript_text=$(echo "$segments_json" | python3 -c '
import sys, json
d = json.load(sys.stdin)
segs = d.get("transcript_segments") or d.get("segments") or []
print("Zylofenix" in " ".join(s.get("text", "") for s in segs))
' 2>/dev/null || echo "False")
            as_assert_eq "transcript text matches canned transcript (distinctive token present)" "True" "$transcript_text"

            speaker_labels=$(echo "$segments_json" | python3 -c '
import sys, json
d = json.load(sys.stdin)
segs = d.get("transcript_segments") or d.get("segments") or []
labels = {s.get("speaker_label") for s in segs if s.get("speaker_label")}
print(len(labels))
' 2>/dev/null || echo 0)
            as_assert_eq "exactly 2 speakers" "2" "$speaker_labels"

            # Issue #660: the speaker rows this lite pipeline just produced must carry
            # 256-dim (v4) vectors — proof the engine, not an absent in-process
            # PyAnnote model, actually served the embedding.
            #
            # POLLED, for the same reason the search assertion below polls: speaker
            # indexing is a FOLLOW-ON task, not part of reaching status=completed.
            # Asserting immediately raced it — every miss (index absent, doc absent,
            # embedding not yet written) collapses through the `|| echo 0` fallbacks to
            # the same "0", which is indistinguishable from "the engine served nothing".
            # That is the failure this assertion exists to detect, so a race here does not
            # merely flake: it reports the #660 regression it is guarding against.
            # Measured 2026-09-13: passed on two runs, failed on the third with actual=0,
            # while transcription had completed and both speakers were correctly detected.
            #
            # Polling does NOT weaken it — the assertion is still exactly 256, and a
            # genuinely absent embedding still fails, just after the wait instead of
            # before it.
            local embedding_dim=0
            for _emb_attempt in $(seq 1 20); do
                embedding_dim=$(docker exec "$(gr_service_container opensearch)" curl -s \
                    'http://localhost:9200/speakers/_search' \
                    -H 'Content-Type: application/json' \
                    -d '{"size":1,"sort":[{"created_at":{"order":"desc"}}],"_source":["embedding"]}' \
                    2>/dev/null \
                    | python3 -c 'import sys,json; hits=json.load(sys.stdin).get("hits",{}).get("hits",[]); print(len((hits[0]["_source"].get("embedding") or [])) if hits else 0)' \
                    2>/dev/null || echo 0)
                [[ "$embedding_dim" == "256" ]] && break
                sleep 3
            done
            as_assert_eq "speaker embedding is 256-dim (v4, via the engine)" "256" "$embedding_dim"
        else
            as_record FAIL "transcription for file $file_uuid"
        fi

        # Search for the distinctive token — indexing runs as a follow-on task,
        # so poll briefly rather than asserting immediately after "completed".
        local search_hit=0
        for _attempt in $(seq 1 20); do
            local hit_uuids
            hit_uuids=$(ac_search "Zylofenix" 2>/dev/null | python3 -c '
import sys, json
d = json.load(sys.stdin)
print(",".join(r.get("file_uuid", "") for r in d.get("results") or []))
' 2>/dev/null || echo "")
            if [[ ",$hit_uuids," == *",$file_uuid,"* ]]; then
                search_hit=1
                break
            fi
            sleep 3
        done
        as_assert_eq "search for 'Zylofenix' returns this file" "1" "$search_hit"


        # Chat via the mocked LLM, grounded in the mocked-ASR transcript.
        local llm_config_uuid=""
        if llm_config_uuid=$(ac_create_llm_config custom mock-gpt "http://mock-llm:5199/v1" "mock-key-not-secret" "lite-rehearsal-llm"); then
            as_record PASS "LLM config created (mocked, provider=custom)"
            # ac_chat_completion needs cookie-session CSRF, not the bearer
            # token ac_login sets — fetch one via /api/auth/token the same
            # way test_lite_mode_mocked_providers.py's api_session fixture
            # does, and export it for the helper.
            local cookie_jar csrf_token
            # In TEST_ROOT (removed by --cleanup), not a bare mktemp an interrupted run
            # leaves in /tmp holding a live session cookie (issue #1195).
            cookie_jar="$TEST_ROOT/.lite-chat-cookie-jar"
            curl -sS -c "$cookie_jar" -X POST "$API_BASE/auth/token" \
                -d "username=${TEST_ADMIN_EMAIL}&password=${TEST_ADMIN_PASSWORD}" >/dev/null
            csrf_token=$(grep -oP 'csrf_token\s+\K\S+' "$cookie_jar" || true)
            rm -f "$cookie_jar"
            if [[ -n "$csrf_token" ]]; then
                export API_CSRF_TOKEN="$csrf_token"
                local chat_out answer citation_count chat_error
                chat_out=$(ac_chat_completion "$llm_config_uuid" "$file_uuid" "What was discussed?" || true)
                answer=$(ac_json_field "$chat_out" answer)
                citation_count=$(ac_json_field "$chat_out" citations)
                chat_error=$(ac_json_field "$chat_out" error)
                if [[ -n "$chat_error" ]]; then
                    # GH #595: an `event: error` frame means the turn ended for a
                    # REASON, not that the model produced nothing — most commonly
                    # the SSRF guard correctly refusing mock-llm's private-network
                    # address (LLM_ALLOW_PRIVATE_ENDPOINTS=false is the default, and
                    # correct, posture). Report the real cause instead of letting
                    # the empty-answer assertion below stand in for it.
                    as_record FAIL "chat completion" "LLM call ended in an error frame: $chat_error"
                else
                    # ⚠️ NOT `as_assert "..." "[[ -n \"$answer\" ]]"`. as_assert runs
                    # `eval "$*"`, and a DOUBLE-quoted expression interpolates $answer
                    # into the command text BEFORE eval parses it — so the model's own
                    # output becomes shell. The mock reply contains a markdown code
                    # fence, whose backticks are command substitution: the harness
                    # actually tried to run it (2026-09-07):
                    #   assertions.sh: line 66: python: command not found
                    #   syntax error near unexpected token `'hello from the mock LLM''
                    # The assertion also proved nothing, since the eval failed rather
                    # than testing emptiness. as_assert_ne compares VALUES and never
                    # evals, so no model output is ever parsed as a command.
                    # (The other as_assert callers are safe: they SINGLE-quote the
                    # expression, so the variable is expanded inside [[ ]] at eval
                    # time, where it is not re-parsed.)
                    as_assert_ne "chat summary non-empty" "" "$answer"
                    as_assert_ge "chat turn has at least one citation" "${citation_count:-0}" 1
                fi
            else
                as_record FAIL "chat completion" "could not obtain csrf_token cookie for chat session"
            fi
        else
            as_record FAIL "LLM config creation"
        fi
    fi

    ac_upload_test_video 600 "lite"  # the WAV above yields no thumbnail; fc_check_thumbnail needs a video
    local alembic_head expected_head
    alembic_head=$(docker exec "$(gr_service_container postgres)" \
        psql -U postgres -d opentranscribe -tAc \
        "SELECT version_num FROM alembic_version" 2>/dev/null || echo "")
    expected_head=$(ver_alembic_head "$REPO_ROOT/backend")
    as_assert_eq "alembic head" "$expected_head" "$alembic_head"

    # Negative path: mock-asr's scenario is selected at server-start via
    # MOCK_ASR_SCENARIO (see the "known deviation" note in the plan this
    # script was written from — the mock has no per-request scenario hook
    # reachable from GladiaProvider itself). Restart the mock-asr container
    # with the error scenario for this one check, then restart it back to
    # "ok" afterward so nothing else in this phase is affected.
    local target="$TEST_ROOT/install/opentranscribe"
    [[ -d "$target" ]] || target="$TEST_ROOT/install"
    pushd "$target" >/dev/null
    MOCK_ASR_SCENARIO=error docker compose -p "$TEST_PROJECT_NAME" \
        -f docker-compose.yml -f deploy/compose/docker-compose.prod.yml \
        -f deploy/compose/docker-compose.lite.yml \
        -f deploy/compose/dev/docker-compose.mock-asr.yml -f deploy/compose/dev/docker-compose.mock-llm.yml \
        up -d --force-recreate --no-deps mock-asr
    popd >/dev/null
    _lm_wait_for_mock_asr_healthy

    local error_file_uuid=""
    if error_file_uuid=$(ac_upload_file "$TEST_SAMPLE_WAV"); then
        local error_status
        error_status=$(
            # A provider error is classified TRANSIENT, so the app retries it (default 3 attempts,
            # exponential backoff with jitter, services/transcription_retry.py) before the file
            # goes to ERROR. Measured in the v0.6.0 rehearsal: failures at +0s, +24s, +52s, +111s
            # and the terminal error at +122s, so the old 120 s budget lost by seconds and only
            # passed when the jitter happened to be short. 300 s covers the budget with margin.
            local deadline=$(( $(date +%s) + 300 ))
            local s="unknown"
            while (( $(date +%s) < deadline )); do
                s=$(ac_curl "$API_BASE/files/$error_file_uuid" 2>/dev/null \
                    | python3 -c 'import sys,json; print(json.load(sys.stdin).get("status",""))' 2>/dev/null || echo "")
                [[ "$s" == "error" || "$s" == "failed" ]] && break
                sleep 5
            done
            echo "$s"
        )
        if [[ "$error_status" == "error" || "$error_status" == "failed" ]]; then
            as_record PASS "negative-path upload reaches error status ($error_status)"
            local error_msg
            error_msg=$(ac_curl "$API_BASE/files/$error_file_uuid" 2>/dev/null \
                | python3 -c 'import sys,json; d=json.load(sys.stdin); print(d.get("last_error_message") or d.get("error_message") or "")' 2>/dev/null || echo "")
            # Key-free: must not leak the mock's api key placeholder verbatim.
            if [[ "$error_msg" != *"mock-key-not-secret"* ]]; then
                as_record PASS "error message contains no leaked API key"
            else
                as_record FAIL "error message leaked the API key" "$error_msg"
            fi
        else
            as_record FAIL "negative-path upload did not reach error status (got '$error_status')"
        fi
        ac_curl -X DELETE "$API_BASE/files/$error_file_uuid" >/dev/null 2>&1 || true
    else
        as_record FAIL "negative-path upload"
    fi

    pushd "$target" >/dev/null
    MOCK_ASR_SCENARIO=ok docker compose -p "$TEST_PROJECT_NAME" \
        -f docker-compose.yml -f deploy/compose/docker-compose.prod.yml \
        -f deploy/compose/docker-compose.lite.yml \
        -f deploy/compose/dev/docker-compose.mock-asr.yml -f deploy/compose/dev/docker-compose.mock-llm.yml \
        up -d --force-recreate --no-deps mock-asr
    popd >/dev/null
    # This recreate had NO wait at all, not even a sleep. Everything after it runs against a
    # mock-asr that may still be starting.
    _lm_wait_for_mock_asr_healthy
}

# The READ-ONLY subset of the v0.6.0 feature checks (lib/feature-checks.sh, mode `lite`): schema,
# privacy policy API, exports, notification stages, stats, community org 404s, AWS ASR message.
# The voice-name toggle and the audited purge are not run here: they mutate speaker rows and
# delete voiceprint data, and this scenario's two speakers come from a mock ASR, not a diarizer.
phase_07b_feature_checks() {
    API_BASE="http://localhost:${TEST_BACKEND_PORT}/api"
    export API_BASE
    TEST_REPORT_FILE="${TEST_REPORT_FILE:-$TEST_ROOT/REPORT.md}"
    export TEST_REPORT_FILE
    if ! ac_login "$TEST_ADMIN_EMAIL" "$TEST_ADMIN_PASSWORD"; then
        as_record FAIL "feature checks: login as the bootstrap admin"
        return 0
    fi
    fc_run_all lite
}

phase_07c_summary() {
    TEST_REPORT_FILE="${TEST_REPORT_FILE:-$TEST_ROOT/REPORT.md}"
    # as_summary deliberately returns 1 when any assertion FAILed. Under
    # set -euo pipefail, a non-zero return from either stage of
    # `as_summary | tee -a ...` trips set -e right here -- phase_08_finish (the
    # informational "stack left running" banner) still follows this phase, so
    # unlike test-upgrade.sh's last-phase case this would abort the WHOLE
    # remaining run, not just skip a "Finished:" line. Same class as #617/#618,
    # ported from test-upgrade.sh's phase_18_summary.
    RELEASE_TEST_EXIT_CODE=0
    as_summary | tee -a "$TEST_REPORT_FILE" || RELEASE_TEST_EXIT_CODE=$?
    {
        echo ""
        echo "Finished: $(date -Iseconds)"
    } >> "$TEST_REPORT_FILE"
}

phase_08_finish() {
    echo
    echo "Stack left running for inspection at: $TEST_ROOT/install/opentranscribe"
    echo "Tear down with: $0 --cleanup"
    echo "Then restart your live deployment with: ./opentr.sh start dev"
}

# ─── Driver ─────────────────────────────────────────────────────────────────
mkdir -p "$TEST_ROOT"
exec > >(tee -a "$TEST_ROOT/run.log") 2>&1

echo "OpenTranscribe Release Test — Scenario C (lite-mode full rehearsal, mocked cloud ASR + LLM)"
echo "Started: $(date -Iseconds)"
echo "Repo:    $REPO_ROOT (commit $(git -C "$REPO_ROOT" rev-parse --short HEAD))"
echo

ensure_secrets_file

phase 00 phase_00_preflight
phase 01 phase_01_build_lite_images
phase 02 phase_02_run_one_liner
phase 03 phase_03_pin_and_layer_overlays
phase 04 phase_04_start_stack
phase 05 phase_05_wait_for_health
phase 06 phase_06_topology_check
phase 06b phase_06b_engine_check
phase 07 phase_07_pipeline_assertions
phase 07b phase_07b_feature_checks
phase 07d demo_leg_phase
phase 07c phase_07c_summary
phase 08 phase_08_finish

echo
echo "Done. Report: $TEST_ROOT/REPORT.md"
echo "Stack left running for inspection. Tear down with: $0 --cleanup"
echo "Then restart your live deployment with: ./opentr.sh start dev"

# Propagate phase 07c's assertion verdict as the script's own exit code (see
# phase_07c_summary's comment). Without this, the capture above makes
# the script exit 0 even when an assertion FAILed -- worse than the truncation bug
# it fixes (silently green instead of noisily truncated). Defaults to 0 for a
# resumed run where phase 07c was already marked done and skipped.
exit "${RELEASE_TEST_EXIT_CODE:-0}"
