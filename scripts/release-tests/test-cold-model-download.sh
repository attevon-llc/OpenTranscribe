#!/bin/bash
# shellcheck disable=SC2329 # the cleanup function is installed with `trap` and ShellCheck 0.12 reports a trap handler as never invoked when the script also calls `exit` (inventory/shell.md F6)
# test-cold-model-download.sh — Scenario D: model provisioning, from an EMPTY cache, on CPU, with
# the images being released.
#
# WHY THIS EXISTS
#
# v0.6.0 shipped a scripts/ops/download-models.py whose `pyannote` group exits 1 on every host from a
# cold cache, CPU and GPU alike. No release gate ran it:
#
#   * the rehearsal installs with OPENTRANSCRIBE_UNATTENDED=1, and setup-opentranscribe.sh's
#     download_ai_models() returns at its first line under that flag; and
#   * every scenario then seeds its model cache from a warm shared copy.
#
# So the one command an interactive `curl | bash` user runs right after install was the one
# command no rehearsal had ever executed. The same holds for v0.8.0's provisioning, which is
# engine-only: `scripts/ops/download-models.sh` runs `ot-engine models pull | convert | export-whisper
# | verify` for every set of engine/models/manifest.toml in the engine image (the GLiNER-PII
# pickle is converted to the pinned safetensors there, in Rust), then fetches the NLTK corpora in
# the backend image.
#
# WHAT IT DOES
#
#   1. Resolves the images under test (davidamacey/opentranscribe-backend:<VERSION> and
#      davidamacey/opentranscribe-engine:<VERSION>), and proves each is the code under test
#      exactly as Scenario A does (gr_assert_image_is_the_code_under_test).
#   2. Runs THIS CHECKOUT'S scripts/ops/download-models.sh once, against one empty cache — the exact
#      pairing an installed user gets. Every `docker run` it makes is labelled and named by a
#      shim `docker` on PATH, so a deadline can stop the containers it started (docker stop,
#      never a kill) and nothing else.
#   3. Checks the resulting cache independently of the exit codes (lib/cold-model-download.py
#      verify): every pulled and converted file at its pinned size, the exported native Whisper
#      layout, a marker entry per set, and the NLTK resources.
# It binds no ports, uses no stock container names and needs no stack stopped, so it can run
# beside the live deployment. 65-rehearse.sh runs it first and hands its cache to Scenario A,
# which then installs from models the shipped downloader produced instead of the warm copy.
#
# EVIDENCE (under TEST_ROOT): groups.tsv (run, rc, seconds, error lines), artifacts.tsv (unit,
# pass|fail, detail), provenance.txt, groups/provision.log,
# cache/ (the cold-produced cache), REPORT.md.
#
# Exit: 0 every check passed · 1 a check failed · 2 misuse · 3 precondition (no image, image not
#       the code under test, a reused root).
#
# Usage:
#   ./scripts/release-tests/test-cold-model-download.sh [--yes] [--dry-run]
#   ./scripts/release-tests/test-cold-model-download.sh --cleanup     # remove the last TEST_ROOT
#
# Env: LOCAL_IMAGE_TAG (default: VERSION), DOWNLOADER_IMAGE (the backend image; overrides it
#      outright, provenance is then recorded UNVERIFIED and the run can never report a pass),
#      OT_ENGINE_IMAGE (the engine image; same), DOWNLOADER_SH (a different download-models.sh,
#      e.g. an unmerged fix; also UNVERIFIED), OT_ENGINE_OPTIONAL_SETS (passed to the script and to
#      the artifact check: the optional and licensed sets it names, or `all`, are provisioned and
#      checked, every other one is neither; never taken from .env: lib/scenario-models.sh),
#      TEST_ROOT, OT_COLD_CACHE_PROVISION_TIMEOUT_S
#      (the provisioning run, default 3600), OT_COLD_CACHE_DEADLINE_S (whole run, default 5400). A run that hits a
#      deadline is a failure (rc 124) or, if never started, missing from groups.tsv
#      (not-measured); a deadline can never produce a pass.
#
# CPU ONLY by construction: nothing here passes --gpus, and the engine's pull, convert and export
# need no card.
#
#   --purge-cache   remove TEST_ROOT/cache (multi-GB, written as uid 1000) and keep the
#                   evidence files. 65-rehearse.sh calls it after Scenario A has seeded.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LIB_DIR="$SCRIPT_DIR/lib"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

TEST_SCENARIO="cold-model-download"
TEST_PROJECT_NAME="${TEST_PROJECT_NAME:-ot-reltest-coldcache}"
# shellcheck source=lib/test-runs-dir.sh
source "$LIB_DIR/test-runs-dir.sh"
TEST_ROOT="${TEST_ROOT:-$OT_TEST_RUNS_DIR/${TEST_PROJECT_NAME}-$(date +%Y%m%d-%H%M%S)}"
TEST_LABEL="com.opentranscribe.release-test=${TEST_SCENARIO}"
LOCAL_IMAGE_TAG="${LOCAL_IMAGE_TAG:-}"
SCRIPT_OVERRIDDEN=0
[[ -n "${DOWNLOADER_SH:-}" ]] && SCRIPT_OVERRIDDEN=1
DOWNLOADER_SH="${DOWNLOADER_SH:-$REPO_ROOT/scripts/ops/download-models.sh}"
ORACLE="$LIB_DIR/cold-model-download.py"
MANIFEST="$REPO_ROOT/engine/models/manifest.toml"

DO_CLEANUP=0
DO_DRY_RUN=0
DO_PURGE=0
PROVISION_TIMEOUT_S="${OT_COLD_CACHE_PROVISION_TIMEOUT_S:-3600}"
DEADLINE_S="${OT_COLD_CACHE_DEADLINE_S:-5400}"
while (($# > 0)); do
    case "$1" in
        --yes) ;; # accepted for symmetry with A-C; nothing here needs confirming
        --cleanup) DO_CLEANUP=1 ;;
        --dry-run) DO_DRY_RUN=1 ;;
        --purge-cache) DO_PURGE=1 ;;
        --help | -h)
            sed -n '2,60p' "$0"; exit 0
            ;;
        *)
            echo "unknown argument: $1" >&2; exit 2
            ;;
    esac
    shift
done

# shellcheck source=lib/guardrails.sh
source "$LIB_DIR/guardrails.sh"
# shellcheck source=lib/versions.sh
source "$LIB_DIR/versions.sh"
# shellcheck source=../lib/compose-labels.sh
source "$REPO_ROOT/scripts/lib/compose-labels.sh"
# shellcheck source=lib/model-cache.sh
source "$LIB_DIR/model-cache.sh"
# shellcheck source=lib/scenario-models.sh
source "$LIB_DIR/scenario-models.sh"
# The scenario's own model choice for the downloader, the mirror and the oracle alike, never this
# host's .env (pre-flight R3).
rsm_export_scenario_models

assert_own_root() {
    case "$(gr_realpath "$1")" in
        "$OT_TEST_RUNS_DIR"/"${TEST_PROJECT_NAME}"-* | /tmp/ot-reltest-*) ;;
        *) gr_die "refusing to remove under '$1': not a ${TEST_PROJECT_NAME} test root" ;;
    esac
}

# The cache is written by the container's appuser (uid 1000), so a host user with another uid
# cannot rm it. The fallback removes it from inside a container — using the image under test,
# addressed by its local image ID, so cleanup never pulls an unpinned helper image.
purge_cache_dirs() {
    local root="$1" image_id
    local blank=()
    [[ -n "$root" && -d "$root" ]] || return 0
    assert_own_root "$root"
    rm -rf "$root/cache" 2>/dev/null && return 0
    image_id="$(docker image inspect --format '{{.Id}}' "${DOWNLOADER_IMAGE:-}" 2>/dev/null || true)"
    if [[ -z "$image_id" ]]; then
        gr_warn "could not remove $root/cache as this user and no local image to remove it with"
        return 1
    fi
    # A locally built image names the stack's compose project; this helper must not.
    cl_blank_label_args blank "$image_id" || blank=()
    docker run --rm --no-healthcheck --name "ot-reltest-coldcache-purge-$$" \
        ${blank[@]+"${blank[@]}"} --entrypoint rm -v "$root:/r" "$image_id" -rf /r/cache
}

if ((DO_CLEANUP)); then
    last="$(gr_last_test_root || true)"
    if [[ -n "${last:-}" && -d "$last" ]]; then
        purge_cache_dirs "$last" || true
        rm -rf "$last" && gr_ok "removed $last"
    fi
    exit 0
fi

if [[ -z "$LOCAL_IMAGE_TAG" ]]; then
    LOCAL_IMAGE_TAG="$(ver_to_version)"
fi
LOCAL_IMAGE_TAG="$(ver_normalize "$LOCAL_IMAGE_TAG")"
IMAGE_OVERRIDDEN=0
[[ -n "${DOWNLOADER_IMAGE:-}" || -n "${OT_ENGINE_IMAGE:-}" ]] && IMAGE_OVERRIDDEN=1
DOWNLOADER_IMAGE="${DOWNLOADER_IMAGE:-davidamacey/opentranscribe-backend:${LOCAL_IMAGE_TAG}}"
ENGINE_IMAGE="${OT_ENGINE_IMAGE:-davidamacey/opentranscribe-engine:${LOCAL_IMAGE_TAG}}"

if ((DO_PURGE)); then
    # Keeps REPORT.md and the TSVs: they are the stage's evidence; only the models go.
    purge_cache_dirs "$TEST_ROOT" && gr_ok "removed the cold cache under $TEST_ROOT (evidence kept)"
    exit $?
fi

if ((DO_DRY_RUN)); then
    echo "backend image:  $DOWNLOADER_IMAGE"
    echo "engine image:   $ENGINE_IMAGE"
    echo "provisioner:    $DOWNLOADER_SH"
    echo "TEST_ROOT:      $TEST_ROOT"
    exit 0
fi

gr_check_test_root
# A reused root is not a cold cache: every pull would find warm models, and an old
# groups/provision.row would stand in for a run that never happened this time. Refuse rather
# than measure something else.
if [[ -n "$(ls -A "$TEST_ROOT" 2>/dev/null)" ]]; then
    gr_warn "TEST_ROOT $TEST_ROOT is not empty — a cold-cache run needs a fresh root (NOT MEASURED)"
    exit 3
fi
mkdir -p "$TEST_ROOT/groups" "$TEST_ROOT/cache"
CACHE="$TEST_ROOT/cache"
mkdir -p "$CACHE/nltk_data" "$CACHE/engine"

# ─── Preconditions (exit 3: nothing about the release was measured) ──────────
for image in "$DOWNLOADER_IMAGE" "$ENGINE_IMAGE"; do
    if ! docker image inspect "$image" >/dev/null 2>&1; then
        gr_warn "image $image is not present — build it first (./scripts/release/release.sh build <version>)"
        exit 3
    fi
done

if ((IMAGE_OVERRIDDEN || SCRIPT_OVERRIDDEN)) || [[ -n "${OT_RELEASE_TEST_ALLOW_STALE_IMAGE:-}" ]]; then
    # Both are how an operator deliberately examines an image that is NOT this release (the
    # stale-image escape makes gr_assert_image_is_the_code_under_test return 0). Evidence
    # about that image is still evidence of failure, never of this release passing.
    echo "UNVERIFIED (image or DOWNLOADER_SH override or OT_RELEASE_TEST_ALLOW_STALE_IMAGE): $DOWNLOADER_IMAGE $ENGINE_IMAGE" \
        >"$TEST_ROOT/provenance.txt"
    gr_warn "image provenance UNVERIFIED — this run can report a failure but never a pass"
elif ! git -C "$REPO_ROOT" diff --quiet HEAD -- scripts/ops/download-models.sh scripts/ops/download-models.py scripts/ops/model_download engine/models/manifest.toml 2>/dev/null; then
    # The working-tree copy is what runs, so an uncommitted edit would be rehearsed and recorded
    # as this commit's downloader.
    echo "UNVERIFIED (the downloader or the engine manifest differs from HEAD): $DOWNLOADER_IMAGE $ENGINE_IMAGE" \
        >"$TEST_ROOT/provenance.txt"
    gr_warn "the downloader has uncommitted changes — this run can fail but never pass"
elif (gr_assert_image_is_the_code_under_test "$DOWNLOADER_IMAGE" \
    "$(git -C "$REPO_ROOT" rev-parse HEAD 2>/dev/null || true)") &&
    (gr_assert_image_is_the_code_under_test "$ENGINE_IMAGE" \
        "$(git -C "$REPO_ROOT" rev-parse HEAD 2>/dev/null || true)"); then
    printf 'verified %s %s\ndownloader-blob %s\nmanifest-blob %s\n' "$DOWNLOADER_IMAGE" "$ENGINE_IMAGE" \
        "$(git -C "$REPO_ROOT" hash-object "$DOWNLOADER_SH")" \
        "$(git -C "$REPO_ROOT" hash-object "$MANIFEST")" \
        >"$TEST_ROOT/provenance.txt"
else
    exit 3
fi

# ─── Where the bytes come from (owner rule 2026-12-19) ───────────────────────
# A pre-publish rehearsal never downloads from the internet what this host already has. By
# default (OT_COLD_CACHE_SOURCE=local) the shipped downloader still runs from the empty cache, but
# `models pull` fetches the Hub sets from a loopback mirror of this host's verified engine cache
# (lib/model-mirror.py; HF_ENDPOINT, which download-models.sh forwards) and checks each file against
# its pinned size and sha256 exactly as against the Hub. The URL-sourced sets and the punkt_tab
# data have no mirror setting in the shipped code, so they are copied in first and the downloader's
# own pinned-hash check skips them. OT_COLD_CACHE_SOURCE=internet downloads everything, as a new
# user does; the post-publish smoke stage is where that path runs for a release.
COLD_SOURCE="${OT_COLD_CACHE_SOURCE:-local}"
MIRROR="$LIB_DIR/model-mirror.py"
MIRROR_PID=""
SHIM_NET=()
PROVISION_ENV=()
case "$COLD_SOURCE" in
    internet) echo "internet" >"$TEST_ROOT/source.txt" ;;
    local)
        local_src="${OT_COLD_CACHE_LOCAL_SOURCE:-}"
        if [[ -z "$local_src" ]]; then
            for candidate in "$(mc_live_cache_dir)" "$OT_SHARED_MODEL_CACHE"; do
                if mc_cold_seed_usable "$candidate"; then
                    local_src="$candidate"
                    break
                fi
            done
        fi
        if [[ -z "$local_src" ]] || ! mc_cold_seed_usable "$local_src"; then
            gr_warn "no verified local model cache to download from (OT_COLD_CACHE_LOCAL_SOURCE, $(mc_live_cache_dir), $OT_SHARED_MODEL_CACHE); provision one, or OT_COLD_CACHE_SOURCE=internet (NOT MEASURED)"
            exit 3
        fi
        if ! python3 "$MIRROR" place-url-sets --manifest "$MANIFEST" --source "$local_src/engine" \
            --dest "$CACHE/engine" --optional-sets "${OT_ENGINE_OPTIONAL_SETS:-}" >"$TEST_ROOT/preplaced.tsv"; then
            gr_warn "the local model source $local_src is incomplete (above) (NOT MEASURED)"
            exit 3
        fi
        if [[ ! -d "$local_src/nltk_data/tokenizers/punkt_tab" ]]; then
            gr_warn "the local model source $local_src has no nltk_data/tokenizers/punkt_tab (NOT MEASURED)"
            exit 3
        fi
        mkdir -p "$CACHE/nltk_data/tokenizers"
        cp -R "$local_src/nltk_data/tokenizers/punkt_tab" "$CACHE/nltk_data/tokenizers/"
        printf 'nltk\tpunkt_tab\tpre-placed from %s\n' "$local_src/nltk_data" >>"$TEST_ROOT/preplaced.tsv"
        : >"$TEST_ROOT/mirror.log"
        python3 "$MIRROR" serve --manifest "$MANIFEST" --source "$local_src/engine" \
            --optional-sets "${OT_ENGINE_OPTIONAL_SETS:-}" \
            --port-file "$TEST_ROOT/mirror.port" --log "$TEST_ROOT/mirror.log" &
        MIRROR_PID=$!
        # Until stop_own_containers takes over (below), an early exit still ends the mirror.
        trap 'kill -TERM "$MIRROR_PID" 2>/dev/null || true' EXIT
        for _ in $(seq 1 100); do
            [[ -s "$TEST_ROOT/mirror.port" ]] && break
            kill -0 "$MIRROR_PID" 2>/dev/null || break
            sleep 0.1
        done
        if [[ ! -s "$TEST_ROOT/mirror.port" ]]; then
            gr_warn "the local model mirror did not start (NOT MEASURED)"
            exit 3
        fi
        # The containers reach the loopback mirror through the host's network namespace.
        SHIM_NET=(--network host)
        PROVISION_ENV=(HF_ENDPOINT="http://127.0.0.1:$(<"$TEST_ROOT/mirror.port")")
        printf 'local %s %s\n' "$local_src" "${PROVISION_ENV[0]}" >"$TEST_ROOT/source.txt"
        gr_ok "Scenario D downloads from the local mirror of $local_src (${PROVISION_ENV[0]})"
        ;;
    *)
        echo "OT_COLD_CACHE_SOURCE must be local or internet, not '$COLD_SOURCE'" >&2
        exit 2
        ;;
esac

# Every `docker run` the provisioning script makes goes through this shim: it adds the test label
# (so the EXIT trap can find and stop exactly these containers), skips the image's HEALTHCHECK
# (a one-shot container never serves the API it probes) and blanks the compose labels a locally
# built image carries (a plain `docker run` of such an image otherwise counts as the stack's
# own service). Any other docker subcommand passes through untouched.
SHIM_DIR="$TEST_ROOT/shim"
mkdir -p "$SHIM_DIR"
shim_blank=()
for image in "$DOWNLOADER_IMAGE" "$ENGINE_IMAGE"; do
    blank=()
    cl_blank_label_args blank "$image" || blank=()
    shim_blank+=("${blank[@]+"${blank[@]}"}")
done
REAL_DOCKER="$(command -v docker)"
{
    echo '#!/bin/bash'
    echo 'if [[ "${1:-}" == run ]]; then'
    echo '    shift'
    printf '    exec %q run --no-healthcheck --label %q' "$REAL_DOCKER" "$TEST_LABEL"
    ((${#SHIM_NET[@]} == 0)) || printf ' %q' "${SHIM_NET[@]}"
    # printf with no arguments still applies its format once and writes `''`: an image with no
    # compose labels would hand docker an empty argument as the image ("invalid reference format").
    ((${#shim_blank[@]} == 0)) || printf ' %q' "${shim_blank[@]}"
    echo ' "$@"'
    echo 'fi'
    printf 'exec %q "$@"\n' "$REAL_DOCKER"
} >"$SHIM_DIR/docker"
chmod +x "$SHIM_DIR/docker"

# Whatever ends this script — a deadline, set -e, Ctrl-C — stops the containers it started.
stop_own_containers() {
    local ids
    ids="$(docker ps -q --filter "label=$TEST_LABEL" 2>/dev/null || true)"
    [[ -n "$ids" ]] && printf '%s\n' "$ids" | xargs -r docker stop -t 10 >/dev/null 2>&1
    rm -rf "$TEST_ROOT/shim" 2>/dev/null || true
    # The mirror is this script's own child: SIGTERM to its PID, never a broader signal.
    [[ -z "$MIRROR_PID" ]] || {
        kill -TERM "$MIRROR_PID" 2>/dev/null
        wait "$MIRROR_PID" 2>/dev/null
    } || true
}
trap stop_own_containers EXIT

# ─── 1. The shipped provisioning script, from an empty cache ────────────────
# CONTAINER_UID_GID is the invoking user's, so the cache is removable without a container.
# OT_IMAGE_TAG is deliberately unset: the images are named explicitly. The script's own bound
# is its docker calls; `timeout` bounds the whole run and the trap stops what it left running.
# FORCE_CPU_MODE=true: this is a CPU-only install, so the NVIDIA streaming models (opted in on GPU
# deployments only, scripts/lib/streaming-optin.sh) are not part of it, whatever a .env here says.
# OT_ENGINE_TUNE=false: the download's GPU tuning step would still run on a host with nvidia-smi.
provision() {
    local started=$SECONDS rc=0 errors
    if ((SECONDS >= DEADLINE_S)); then
        gr_warn "provisioning not started: the ${DEADLINE_S}s run deadline has passed (NOT MEASURED)"
        return 0
    fi
    env ${PROVISION_ENV[@]+"${PROVISION_ENV[@]}"} PATH="$SHIM_DIR:$PATH" OT_ENGINE_IMAGE="$ENGINE_IMAGE" DOWNLOADER_IMAGE="$DOWNLOADER_IMAGE" \
        OT_ENGINE_MODELS=true OT_ENGINE_OPTIONAL_SETS="${OT_ENGINE_OPTIONAL_SETS:-}" FORCE_CPU_MODE=true \
        OT_ENGINE_TUNE=false \
        CONTAINER_UID_GID="$(id -u):$(id -g)" OPENTRANSCRIBE_UNATTENDED=1 \
        timeout --kill-after=30 "$PROVISION_TIMEOUT_S" \
        bash "$DOWNLOADER_SH" "$CACHE" >"$TEST_ROOT/groups/provision.log" 2>&1 || rc=$?
    if ((rc == 124 || rc == 137)); then
        docker ps -q --filter "label=$TEST_LABEL" | xargs -r docker stop -t 10 >/dev/null 2>&1 || true
        rc=124
    fi
    # The script's own error lines. It can exit 0 only when nothing failed, but the oracle counts
    # these so a logged error is never folded into a pass.
    errors="$(grep -c '\[ERROR\]' "$TEST_ROOT/groups/provision.log" || true)"
    printf '%s\t%s\t%s\t%s\n' provision "$rc" "$((SECONDS - started))" "${errors:-0}" \
        >"$TEST_ROOT/groups/provision.row"
    if ((rc == 0)); then
        gr_ok "download-models.sh exited 0 ($((SECONDS - started))s)"
    else
        # Diagnostics first, while they exist: the log is the only record of why.
        gr_warn "download-models.sh exited $rc — last lines of $TEST_ROOT/groups/provision.log:"
        tail -25 "$TEST_ROOT/groups/provision.log" | sed 's/^/      /' >&2
    fi
}
gr_log "download-models.sh from an empty cache (engine sets + NLTK, CPU) …"
provision
: >"$TEST_ROOT/groups.tsv"
if [[ -f "$TEST_ROOT/groups/provision.row" ]]; then
    cat "$TEST_ROOT/groups/provision.row" >>"$TEST_ROOT/groups.tsv"
fi

# ─── 2. Independent artifact check ──────────────────────────────────────────
verify_rc=0
python3 "$ORACLE" verify --cache "$CACHE" --manifest "$MANIFEST" --units engine,nltk \
    --optional-sets "${OT_ENGINE_OPTIONAL_SETS:-}" \
    >"$TEST_ROOT/artifacts.tsv" || verify_rc=$?
while IFS=$'\t' read -r g verdict detail; do
    if [[ "$verdict" == "pass" ]]; then gr_ok "artifacts: $g"; else gr_warn "artifacts: $g — $detail"; fi
done <"$TEST_ROOT/artifacts.tsv"

# ─── Verdict ────────────────────────────────────────────────────────────────
download_v="$(python3 "$ORACLE" outcome --root "$TEST_ROOT" --criterion download)"
weights_v="$(python3 "$ORACLE" outcome --root "$TEST_ROOT" --criterion weights)"
{
    echo "# Scenario D — cold-cache model provisioning"
    echo
    echo "- images: \`$DOWNLOADER_IMAGE\`, \`$ENGINE_IMAGE\` ($(head -1 "$TEST_ROOT/provenance.txt"))"
    echo "- provisioner: \`scripts/ops/download-models.sh\` at $(git -C "$REPO_ROOT" rev-parse --short HEAD 2>/dev/null || echo '?')"
    echo "- CPU-only (nothing here requests a GPU)"
    echo "- model source: $(<"$TEST_ROOT/source.txt")"
    if [[ -s "$TEST_ROOT/mirror.log" ]]; then
        echo "- served by the local mirror: $(grep -c $'^200\t' "$TEST_ROOT/mirror.log" || true) file(s), refused: $(grep -vc $'^200\t' "$TEST_ROOT/mirror.log" || true) (mirror.log)"
    fi
    if [[ -s "$TEST_ROOT/preplaced.tsv" ]]; then
        echo "- copied in before the run (no mirror setting in the shipped code): $(cut -f1,2 "$TEST_ROOT/preplaced.tsv" | tr '\t\n' '/ ')(preplaced.tsv)"
    fi
    echo
    echo "| criterion | outcome | detail |"
    echo "|---|---|---|"
    echo "| cold-cache-model-download | ${download_v%%$'\t'*} | ${download_v#*$'\t'} |"
    echo "| cold-cache-weights-present | ${weights_v%%$'\t'*} | ${weights_v#*$'\t'} |"
    echo
    echo "| run | rc | seconds |"
    echo "|---|---|---|"
    while IFS=$'\t' read -r g rc secs _; do echo "| $g | $rc | $secs |"; done <"$TEST_ROOT/groups.tsv"
} >"$TEST_ROOT/REPORT.md"
gr_log "report: $TEST_ROOT/REPORT.md"

if [[ "${download_v%%$'\t'*}" == "pass" && "${weights_v%%$'\t'*}" == "pass" &&
    $verify_rc -eq 0 ]]; then
    gr_ok "Scenario D passed"
    exit 0
fi
if [[ "${download_v%%$'\t'*}" == "fail" || "${weights_v%%$'\t'*}" == "fail" ]]; then
    exit 1
fi
exit 3
