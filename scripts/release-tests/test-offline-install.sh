#!/bin/bash
# Scenario O: install the offline package with no network and prove it runs (namespace ot-reltest-o).
#
# The offline package (scripts/build/build-offline-package.sh) and its installer
# (scripts/ops/install-offline-package.sh) were validated by configuration only. This scenario runs
# them: the installer runs as root inside a helper container with `--network none` (it reaches the
# daemon only through the mounted socket), the stack starts on an `internal: true` network
# (deploy/compose/dev/docker-compose.offline-internal.yml) so no container has egress, and one short
# file is uploaded, transcribed and found by search. Any image pull on the daemon during the run,
# any image id that differs from the package's, and any failed upload, COMPLETED or search check
# fails the scenario.
#
# Call form:
#   test-offline-install.sh --package DIR [--gpu] [--yes] [--force]
#   test-offline-install.sh --build [--version V] [--gpu] [--yes] [--force]
#   test-offline-install.sh --cleanup [--yes]      remove only ot-reltest-o resources
#   test-offline-install.sh --dry-run ...          print the plan, touch nothing, need no daemon
#
# Env: OT_SCENARIO_NS (default ot-reltest-o), TEST_ROOT, OT_TEST_RUNS_DIR,
#      OT_OFFLINE_HELPER_IMAGE (default davidamacey/opentranscribe-backend:${OT_IMAGE_TAG:-latest}),
#      OFFLINE_MODEL_CACHE_SOURCE (required by --build: nothing is downloaded), OT_OFFLINE_READY_TIMEOUT_S,
#      OT_IMAGE_TAG (required by --build: the release's image tag, e.g. v0.7.0; never latest),
#      TEST_ADMIN_PASSWORD (default: generated once per run, kept 0600 in TEST_ROOT, never printed).
#
# The helper image is a release image (no new image); the host's docker CLI and compose plugin are
# mounted into it read-only because no release image ships them. Files the installer writes are
# root-owned, so they are removed from inside a helper container, never with a host rm.
# Exit codes: 0 every check passed - 1 a check failed or a guard refused - 2 misuse.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LIB_DIR="$SCRIPT_DIR/lib"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

export OT_SCENARIO_NS="${OT_SCENARIO_NS:-ot-reltest-o}"
TEST_SCENARIO="offline-install"
TEST_PROJECT_NAME="$OT_SCENARIO_NS"
export COMPOSE_PROJECT_NAME="$TEST_PROJECT_NAME"
TEST_ROOT_DEFAULTED=0
[[ -n "${TEST_ROOT:-}" ]] || TEST_ROOT_DEFAULTED=1
# shellcheck source=lib/test-runs-dir.sh
source "$LIB_DIR/test-runs-dir.sh"
TEST_ROOT="${TEST_ROOT:-$OT_TEST_RUNS_DIR/${TEST_PROJECT_NAME}-$(date +%Y%m%d-%H%M%S)}"
TEST_LABEL="com.opentranscribe.release-test=${TEST_SCENARIO}"
# No host port is published (the network is internal), so there is no port block to guard.
TEST_PORTS="${TEST_PORTS:-}"
TEST_ADMIN_EMAIL="${TEST_ADMIN_EMAIL:-admin@example.com}"
TEST_ADMIN_PASSWORD="${TEST_ADMIN_PASSWORD:-}"
OI_MEDIA_DIR="$REPO_ROOT/backend/tests/fixtures/media"
OI_SAMPLE="$OI_MEDIA_DIR/fox_speech.wav" # "the quick brown fox jumps over the lazy dog"
OI_SEARCH_TERM="fox"
OI_OVERLAY="$REPO_ROOT/deploy/compose/dev/docker-compose.offline-internal.yml"
OI_READY_TIMEOUT_S="${OT_OFFLINE_READY_TIMEOUT_S:-900}"

DO_CLEANUP=0 DO_FORCE=0 DO_DRY_RUN=0 DO_BUILD=0 USE_GPU=0
OI_PACKAGE="" OI_VERSION=""

# shellcheck source=lib/scenario.sh
source "$LIB_DIR/scenario.sh"
export TEST_SCENARIO TEST_PROJECT_NAME TEST_ROOT TEST_LABEL TEST_PORTS
# shellcheck source=lib/guardrails.sh
source "$LIB_DIR/guardrails.sh"
# shellcheck source=lib/api-client.sh
source "$LIB_DIR/api-client.sh"
TEST_REPORT_FILE="${TEST_REPORT_FILE:-$TEST_ROOT/REPORT.md}"
# shellcheck source=lib/assertions.sh
source "$LIB_DIR/assertions.sh"
# shellcheck source=lib/scenario-models.sh
source "$LIB_DIR/scenario-models.sh"
# shellcheck source=lib/model-cache.sh
source "$LIB_DIR/model-cache.sh"
# shellcheck source=../lib/streaming-optin.sh
source "$REPO_ROOT/scripts/lib/streaming-optin.sh"
# shellcheck source=../lib/search-tokenizer.sh
source "$REPO_ROOT/scripts/lib/search-tokenizer.sh"
# shellcheck source=lib/versions.sh
source "$LIB_DIR/versions.sh"
# shellcheck source=lib/test-secrets.sh
source "$LIB_DIR/test-secrets.sh"
# shellcheck source=lib/feature-checks.sh
source "$LIB_DIR/feature-checks.sh"

INSTALL_DIR="$TEST_ROOT/install"

oi_usage() {
    sed -n '/^# Call form:/,/^# Env:/p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

# oi_compose_plugin -- the host's docker compose plugin binary, to mount into the helper.
oi_compose_plugin() {
    local p
    for p in /usr/libexec/docker/cli-plugins /usr/lib/docker/cli-plugins /usr/local/libexec/docker/cli-plugins \
        /usr/local/lib/docker/cli-plugins "$HOME/.docker/cli-plugins"; do
        [[ -x "$p/docker-compose" ]] && {
            printf '%s\n' "$p/docker-compose"; return 0
        }
    done
    return 1
}

# oi_helper_run SCRIPT -- run SCRIPT with bash as root in a helper container that has NO network.
#   Carries both ownership labels, so teardown by label finds it. The package is mounted read-only; the
#   install directory at the same absolute path, so the bind mounts Compose writes resolve on the host.
oi_helper_run() {
    local docker_bin plugin image kv port_env=()
    for kv in "${SC_PORT_VARS[@]}"; do port_env+=(-e "${kv%%=*}"); done
    docker_bin="$(readlink -f "$(command -v docker)")"
    plugin="$(oi_compose_plugin)" || gr_die "no docker compose plugin found on the host to mount into the helper"
    image="${OT_OFFLINE_HELPER_IMAGE:-davidamacey/opentranscribe-backend:${OT_IMAGE_TAG:-latest}}"
    docker run --rm --pull never --network none -u 0 --workdir /package \
        --label "$TEST_LABEL" --label "com.docker.compose.project=${OT_SCENARIO_NS}-helper" \
        -v /var/run/docker.sock:/var/run/docker.sock \
        -v "$docker_bin:/usr/local/bin/docker:ro" \
        -v "$plugin:/usr/local/lib/docker/cli-plugins/docker-compose:ro" \
        -v "$OI_PACKAGE:/package:ro" \
        -v "$INSTALL_DIR:$INSTALL_DIR" \
        -v "$LIB_DIR:/ot-lib:ro" -v "$OI_OVERLAY:/ot-overlay.yml:ro" \
        -e OT_INSTALL_DIR="$INSTALL_DIR" -e OT_SCENARIO_NS="$OT_SCENARIO_NS" \
        -e COMPOSE_PROJECT_NAME="$OT_SCENARIO_NS" -e OT_GPU="$USE_GPU" "${port_env[@]}" \
        -e INITIAL_ADMIN_EMAIL -e INITIAL_ADMIN_PASSWORD \
        --entrypoint bash "$image" -c "$1"
}

# oi_admin_password -- the bootstrap admin password of this run. The hardened offline install seeds
#   no known credential (backend/app/initial_data.py generates one when INITIAL_ADMIN_PASSWORD is
#   empty), so phase 04 writes this one into the install's .env before the first start. Generated
#   once and kept 0600 under TEST_ROOT so a resumed phase logs in with the same one; never printed.
oi_admin_password() {
    local file="$TEST_ROOT/.admin-password"
    if [[ -n "$TEST_ADMIN_PASSWORD" ]]; then
        printf '%s\n' "$TEST_ADMIN_PASSWORD"
        return 0
    fi
    if [[ ! -s "$file" ]]; then
        (umask 077 && openssl rand -hex 16 >"$file") || gr_die "could not generate the test admin password"
    fi
    cat "$file"
}

# oi_remove_install_dir -- empty the install directory from INSIDE a helper (its files are root-owned).
oi_remove_install_dir() {
    [[ "$INSTALL_DIR" == "$OT_TEST_RUNS_DIR/${OT_SCENARIO_NS}-"*/install ]] ||
        gr_die "refusing to empty '$INSTALL_DIR': not an $OT_SCENARIO_NS run's install directory"
    [[ -d "$INSTALL_DIR" ]] || return 0
    oi_helper_run 'find "$OT_INSTALL_DIR" -mindepth 1 -delete'
}

# oi_cleanup -- remove ONLY this namespace's resources. Containers, volumes and networks first (the
#   harness's labelled cleanup), then the install tree from inside a helper; a tree failure never stops
#   the container removal and is reported through the exit code. Never `docker rmi`: the loaded images
#   are the release's own build.
oi_cleanup() {
    local last rc=0 built
    if ((TEST_ROOT_DEFAULTED == 1)) && last="$(gr_last_test_root)" && [[ -n "$last" && -d "$last" ]]; then
        TEST_ROOT="$last"
        INSTALL_DIR="$TEST_ROOT/install"
    fi
    OI_PACKAGE="${OI_PACKAGE:-$TEST_ROOT}"
    built="$(oi_built_package_dir)"
    oi_events_stop >/dev/null 2>&1 || true
    # Pass 1 stops and removes the containers, volumes and networks; its test-root removal may fail on the
    # installer's root-owned files, and a gr_die there must not stop the rest (subshell). The tree is
    # then emptied inside a helper and pass 2 removes the now-empty root (keeping evidence as asked).
    (gr_cleanup 0) || rc=$?
    oi_remove_install_dir || {
        echo "WARNING: the install tree under $INSTALL_DIR could not be emptied" >&2
        rc=1
    }
    (gr_cleanup 0) || rc=$?
    [[ -z "$built" ]] || rm -rf -- "$built" || rc=1
    return "$rc"
}

# oi_built_package_dir -- the package directory a --build run made, only if it is exactly one this script
#   builds (below $REPO_ROOT/offline-package-build/linux); empty otherwise. It is the run's own non-root
#   output, so a plain rm of that one directory is enough.
oi_built_package_dir() {
    local dir=""
    [[ -f "$TEST_ROOT/package-path" ]] && dir="$(<"$TEST_ROOT/package-path")"
    if [[ "$dir" == "$REPO_ROOT/offline-package-build/linux/opentranscribe-offline-v"* && -d "$dir" ]]; then
        printf '%s\n' "$dir"
    fi
}

# The daemon is shared and `docker events --since` replays only a small ring buffer, so a window query
# can miss pulls. A stream started before the install and read after the run cannot.
#   oi_events_start -- background stream of image pull and load events to $TEST_ROOT/image-events.log
#   oi_events_stop  -- stop it; records 1 or 0 in $TEST_ROOT/events.alive (0: it died, nothing can be ruled out)
oi_events_start() {
    : >"$TEST_ROOT/image-events.log"
    docker events --filter type=image --filter event=pull --filter event=load \
        --format '{{.Action}} {{.Actor.ID}} {{.Actor.Attributes.name}}' >>"$TEST_ROOT/image-events.log" 2>>"$TEST_ROOT/image-events.err" &
    echo "$!" >"$TEST_ROOT/events.pid"
    sleep 1
}

oi_events_stop() {
    local pid alive=0
    [[ -f "$TEST_ROOT/events.pid" ]] || return 0
    pid="$(<"$TEST_ROOT/events.pid")"
    if kill -0 "$pid" 2>/dev/null; then
        alive=1
        kill "$pid" 2>/dev/null || true
    fi
    echo "$alive" >"$TEST_ROOT/events.alive"
    rm -f "$TEST_ROOT/events.pid"
}

# oi_watched_repos DIR -- the repositories whose pulls count: the package's tags and every `image:` the
#   installed compose files name (variables and tags dropped). Pulls of other projects' images on the
#   shared daemon are not this scenario's.
oi_watched_repos() {
    {
        oi_package_images "$1" | awk '{print $1}'
        local f
        for f in "$INSTALL_DIR/docker-compose.yml" "$INSTALL_DIR"/deploy/compose/docker-compose.offline.yml \
            "$INSTALL_DIR"/deploy/compose/docker-compose.engine-gpu.yml; do
            [[ -r "$f" ]] && sed -n 's/^[[:space:]]*image:[[:space:]]*//p' "$f"
        done
    } 2>/dev/null | sed -E 's/["'"'"']//g; s/\$\{[^}]*:-([^}]*)\}/\1/g; s/:[^/:]*$//; s/\$.*$//' | sed '/^$/d' | sort -u
}

# oi_check_no_pulls DIR -- PASS only when the stream ran for the whole install and run (events.alive=1)
#   and saw no pull of a watched repository. A dead stream is a FAIL, never a pass.
oi_check_no_pulls() {
    local alive="" log="$TEST_ROOT/image-events.log" repos pulls=""
    [[ -f "$TEST_ROOT/events.alive" ]] && alive="$(<"$TEST_ROOT/events.alive")"
    if [[ "$alive" != 1 || ! -f "$log" ]]; then
        as_record FAIL "no image pulled during install and run" "the docker events stream was not running at the end: pulls could not be ruled out"
        return 0
    fi
    repos="$(oi_watched_repos "$1")"
    while read -r action _ name; do
        [[ "$action" == pull ]] || continue
        if grep -qxF -- "${name%:*}" <<<"$repos"; then pulls+="$name;"; fi
    done <"$log"
    if [[ -n "$pulls" ]]; then
        as_record FAIL "no image pulled during install and run" "$pulls"
    else
        as_record PASS "no image pulled during install and run"
    fi
}

# oi_package_images DIR -- "<tag> sha256:<config id>" for every image tar of the package, read from the
#   manifest.json inside each tar (docker save format), so the expected ids come from the package itself.
#   An image the archive names by no tag (`docker save` of a digest reference) is "<untagged:FILE> <id>":
#   `docker load` restores nothing a compose file could ask for.
oi_package_images() {
    python3 -I - "$1/docker-images" <<'PY'
import json, sys, tarfile
from pathlib import Path

for tar_path in sorted(Path(sys.argv[1]).glob("*.tar")):
    with tarfile.open(tar_path) as tar:
        manifest = json.load(tar.extractfile("manifest.json"))
    for entry in manifest:
        config_id = entry["Config"].rsplit("/", 1)[-1].removesuffix(".json")
        for tag in entry.get("RepoTags") or [f"<untagged:{tar_path.name}>"]:
            print(f"{tag} sha256:{config_id}")
PY
}

# oi_familiar -- stdin's image references in the short form `docker save` writes into RepoTags: no
#   `docker.io/` and no `library/` prefix. Applied to both sides of a comparison.
oi_familiar() {
    sed -E 's#^docker\.io/##; s#^library/##'
}

# oi_check_compose_refs DIR -- every image the installed compose files name literally (the base file and
#   the offline overlay; an interpolated line names nothing until compose resolves it) is a tag one of
#   the package's archives carries. This daemon already holds every image, so a reference the package
#   cannot satisfy on a clean machine (a digest-pinned name, which `docker load` never restores) would
#   otherwise start here and fail only for a real air-gapped user.
oi_check_compose_refs() {
    local tags ref n=0 missing=()
    tags="$(oi_package_images "$1" | awk '{print $1}' | oi_familiar)" || tags=""
    while IFS= read -r ref; do
        [[ -n "$ref" ]] || continue
        n=$((n + 1))
        grep -qxF -- "$(oi_familiar <<<"$ref")" <<<"$tags" || missing+=("$ref")
    done < <(sed -n 's/^[[:space:]]*image:[[:space:]]*//p' "$INSTALL_DIR/docker-compose.yml" \
        "$INSTALL_DIR/deploy/compose/docker-compose.offline.yml" 2>/dev/null |
        sed -E "s/[\"']//g; s/[[:space:]]+\$//" | awk 'index($0, "$") == 0' | sort -u)
    if ((n == 0)); then
        as_record FAIL "every compose image is a tag the package loads" "no image: line read under $INSTALL_DIR"
    elif ((${#missing[@]})); then
        as_record FAIL "every compose image is a tag the package loads" "not in any archive: ${missing[*]}"
    else
        as_record PASS "every compose image is a tag the package loads" "$n images"
    fi
}

# oi_containerd_store -- true when the daemon uses the containerd image store, where `docker image inspect`
#   .Id is a manifest digest and not the config id the tar's manifest.json names.
oi_containerd_store() {
    local status
    status="$(docker info --format '{{.DriverStatus}}' 2>/dev/null || true)"
    [[ "$status" == *io.containerd.snapshotter* ]]
}

# oi_check_image_ids DIR -- every image the package carries was LOADED by the installer (a load event for its
#   tag or id in the stream) and sits under the same id. On a containerd image store the id comparison is
#   skipped with that reason, never failed.
oi_check_image_ids() {
    local rows tag want have bad=0 n=0 log="$TEST_ROOT/image-events.log" containerd=0
    rows="$(oi_package_images "$1")" || rows=""
    if [[ -z "$rows" ]]; then
        as_record FAIL "loaded image ids match the package manifest" "no image tags read from $1/docker-images"
        return 0
    fi
    oi_containerd_store && containerd=1
    while read -r tag want; do
        n=$((n + 1))
        if [[ "$tag" == "<untagged:"* ]]; then
            bad=$((bad + 1))
            as_record FAIL "every package image archive names a tag" "$tag ($want) loads as an image nothing can name"
            continue
        fi
        if ! grep -qE "^load .*(${tag//./\\.}|${want#sha256:})" "$log" 2>/dev/null; then
            bad=$((bad + 1))
            as_record FAIL "install.sh loaded the package image: $tag" "no load event for $tag or $want"
            continue
        fi
        ((containerd == 0)) || continue
        have="$(docker image inspect --format '{{.Id}}' "$tag" 2>/dev/null || true)"
        if [[ "$have" != "$want" ]]; then
            bad=$((bad + 1))
            as_record FAIL "image id matches the package: $tag" "package $want, daemon '${have:-missing}'"
        fi
    done <<<"$rows"
    if ((containerd == 1)); then
        as_record SKIP "image ids compared with the package manifest" "containerd image store: .Id is a manifest digest, load events were checked instead"
    fi
    ((bad > 0)) || as_record PASS "package images loaded by the installer" "$n images"
}

# oi_curl ARGS... -- curl from a client container on the stack's internal network (no host port exists).
#   The image is the one the stack's own minio runs: it ships curl and is already loaded.
oi_curl() {
    docker run --rm -i --pull never --label "$TEST_LABEL" --network "${OT_SCENARIO_NS}_default" \
        -v "$OI_MEDIA_DIR:$OI_MEDIA_DIR:ro" --entrypoint curl "$OI_CLIENT_IMAGE" "$@"
}

# oi_use_stack_api -- from here on every curl of the harness libraries runs in the client container.
oi_use_stack_api() {
    curl() { oi_curl "$@"; }
    API_BASE="http://backend:8080/api"
}

# ─── Phases ─────────────────────────────────────────────────────────────────

phase_00_preflight() {
    ensure_secrets_file
    [[ -f "$OI_SAMPLE" ]] || gr_die "test fixture missing: $OI_SAMPLE"
    [[ -f "$OI_OVERLAY" ]] || gr_die "overlay missing: $OI_OVERLAY"
    gr_preflight
}

# oi_seed_streaming_sets CACHE -- hard-link the NVIDIA streaming sets, which the package must carry,
#   into the build's cache from the first local cache that has them: the seed source (Scenario D's
#   CPU-only cache has none), else this host's verified caches. Nothing is downloaded.
oi_seed_streaming_sets() {
    local cache="$1" source entry
    for source in "$OFFLINE_MODEL_CACHE_SOURCE" "$(mc_live_cache_dir)" "$OT_SHARED_MODEL_CACHE"; do
        [[ -z "$(ot_streaming_missing_sets "$source/engine" "$REPO_ROOT/engine/models/manifest.toml")" ]] || continue
        mkdir -p "$cache/engine"
        for entry in $OT_STREAMING_OPTIN_SETS; do
            cp -aln "$source/engine/${entry%%:*}" "$cache/engine/" 2>/dev/null ||
                cp -an "$source/engine/${entry%%:*}" "$cache/engine/" ||
                gr_die "could not copy the streaming set ${entry%%:*} from $source"
        done
        gr_log "NVIDIA streaming sets for the package taken from $source"
        return 0
    done
    gr_die "no local model cache holds the NVIDIA streaming sets ($OFFLINE_MODEL_CACHE_SOURCE, $(mc_live_cache_dir), $OT_SHARED_MODEL_CACHE): provision one with scripts/ops/download-models.sh on a GPU deployment"
}

phase_01_build_package() {
    ((DO_BUILD == 1)) || return 0
    [[ -n "${OFFLINE_MODEL_CACHE_SOURCE:-}" ]] || gr_die "--build needs OFFLINE_MODEL_CACHE_SOURCE (a provisioned model cache): nothing is downloaded"
    # Without the release's tag the package saves, and the stack runs, whatever :latest is on this host.
    [[ -n "${OT_IMAGE_TAG:-}" && "$OT_IMAGE_TAG" != latest ]] ||
        gr_die "--build needs OT_IMAGE_TAG set to the release's image tag (e.g. v0.7.0), not '${OT_IMAGE_TAG:-}': the package would carry :latest, not the images under test"
    # The build provisions a model cache: keep it inside this run (never the live ./models), and set
    # OT_ENGINE_TUNE=false so download-models.sh does not start its GPU tuning run on a card nobody
    # booked. No breached-password list: building it is about a million requests to the internet over
    # hours (the rehearsal uses no internet and the leg has 7200 s); the backend skips the check
    # without it. The package carries the NVIDIA streaming models, as a release's does, whatever this
    # host's .env says about its own deployment; HF_ENDPOINT points at a closed loopback port, so a
    # set the local caches lack fails the build instead of being downloaded. The Whisper model,
    # optional sets and INT8 copies are the scenario's own, never this host's .env
    # (lib/scenario-models.sh, pre-flight R3).
    oi_seed_streaming_sets "$TEST_ROOT/models"
    (cd "$REPO_ROOT" && rsm_export_scenario_models && printf 'n\n' |
        INCLUDE_PASSWORD_BLOCKLIST=false MODEL_CACHE_DIR="$TEST_ROOT/models" OT_ENGINE_TUNE=false \
            OT_ENGINE_STREAMING_MODELS=true DEPLOYMENT_MODE=full FORCE_CPU_MODE=false \
            DETECTED_DEVICE=cuda HF_ENDPOINT=http://127.0.0.1:9 \
            scripts/build/build-offline-package.sh --local "${OI_VERSION:-offline-rehearsal}") ||
        gr_die "build-offline-package.sh failed"
    OI_PACKAGE="$REPO_ROOT/offline-package-build/linux/opentranscribe-offline-v${OI_VERSION:-offline-rehearsal}"
    printf '%s\n' "$OI_PACKAGE" >"$TEST_ROOT/package-path"
}

phase_02_install_no_network() {
    [[ -x "$OI_PACKAGE/install.sh" ]] || gr_die "no install.sh in package '$OI_PACKAGE'"
    mkdir -p "$INSTALL_DIR"
    oi_events_start
    oi_helper_run 'yes y | /package/install.sh' ||
        as_record FAIL "install.sh ran to completion with no network" "see the installer output above"
}

# oi_check_streaming_sets DIR -- the package carries the NVIDIA streaming sets at the manifest's pinned
#   sizes and marked verified: the Scenario D oracle, asked for them by name.
oi_check_streaming_sets() {
    local wanted="" entry out
    for entry in $OT_STREAMING_OPTIN_SETS; do wanted+="${wanted:+,}${entry%%:*}"; done
    if out="$(python3 "$LIB_DIR/cold-model-download.py" verify --cache "$1/models" --units engine \
        --manifest "$REPO_ROOT/engine/models/manifest.toml" --optional-sets "$wanted" 2>&1)"; then
        as_record PASS "the package carries the NVIDIA streaming models" "$wanted"
    else
        as_record FAIL "the package carries the NVIDIA streaming models" "${out//$'\n'/; }"
    fi
}

# oi_check_search_tokenizer DIR -- the package's engine models hold the search embedder's verified
#   tokenizer.json, the only source an offline backend has (phase 06's search assertion needs it).
oi_check_search_tokenizer() {
    local out
    out="$(ot_search_tokenizer_problems "$1/models/engine")"
    if [[ -z "$out" ]]; then
        as_record PASS "the package carries the search embedder's tokenizer" "$OT_SEARCH_TOKENIZER_SETS"
    else
        as_record FAIL "the package carries the search embedder's tokenizer" "${out//$'\n'/; }"
    fi
}

phase_03_image_ids() {
    oi_check_streaming_sets "$OI_PACKAGE"
    oi_check_search_tokenizer "$OI_PACKAGE"
    oi_check_image_ids "$OI_PACKAGE"
    oi_check_compose_refs "$OI_PACKAGE"
}

phase_04_start_internal_stack() {
    [[ -n "${FRONTEND_PORT:-}" ]] || sc_export_port_block "$(python3 "$REPO_ROOT/scripts/lib/port_blocks.py" offset rh-o)"
    local files="-f docker-compose.yml -f deploy/compose/docker-compose.offline.yml" password
    password="$(oi_admin_password)"
    # The bootstrap admin, in .env before the first start (the same documented path Scenarios A and C
    # use). The values reach the helper by name only (-e NAME), never on a command line.
    INITIAL_ADMIN_EMAIL="$TEST_ADMIN_EMAIL" INITIAL_ADMIN_PASSWORD="$password" oi_helper_run 'set -e; cd "$OT_INSTALL_DIR"
for key in INITIAL_ADMIN_EMAIL INITIAL_ADMIN_PASSWORD; do
    grep -v "^${key}=" .env >.env.next || true
    printf "%s=%s\n" "$key" "${!key}" >>.env.next
    cat .env.next >.env && rm -f .env.next
done' || as_record FAIL "bootstrap admin written to the install's .env" "the helper failed"
    if ((USE_GPU == 1)); then files+=" -f deploy/compose/docker-compose.engine-gpu.yml"; fi
    files+=" -f deploy/compose/dev/docker-compose.offline-internal.yml"
    oi_helper_run "set -e; cd \"\$OT_INSTALL_DIR\"
source /ot-lib/compose-patch.sh
source /ot-lib/scenario-names.sh
sc_apply_namespace \"\$OT_INSTALL_DIR\"
mkdir -p deploy/compose/dev && cp /ot-overlay.yml deploy/compose/dev/docker-compose.offline-internal.yml
grep -q '^COMPOSE_PROJECT_NAME=' .env && sed -i \"s|^COMPOSE_PROJECT_NAME=.*|COMPOSE_PROJECT_NAME=\$OT_SCENARIO_NS|\" .env || echo \"COMPOSE_PROJECT_NAME=\$OT_SCENARIO_NS\" >>.env
docker compose -p \"\$OT_SCENARIO_NS\" $files up -d --pull never" ||
        as_record FAIL "stack started on the internal network from the loaded images" "compose up failed"
}

phase_05_wait_healthy() {
    local minio
    minio="$(docker ps -q --filter "label=com.docker.compose.project=${OT_SCENARIO_NS}" --filter "label=com.docker.compose.service=minio" | head -n 1 || true)"
    OI_CLIENT_IMAGE="$(docker inspect --format '{{.Config.Image}}' "$minio" 2>/dev/null || true)"
    [[ -n "$OI_CLIENT_IMAGE" ]] || {
        as_record FAIL "stack reached healthy" "no minio container to take the client image from"
        return 0
    }
    echo "$OI_CLIENT_IMAGE" >"$TEST_ROOT/client-image"
    oi_use_stack_api
    if (ac_wait_for_health "$OI_READY_TIMEOUT_S"); then
        as_record PASS "stack reached healthy with no egress"
    else
        as_record FAIL "stack reached healthy with no egress" "no /health within ${OI_READY_TIMEOUT_S}s"
    fi
}

phase_06_pipeline() {
    oi_use_stack_api
    local fid="" hits=0 segs=0 i password
    password="$(oi_admin_password)"
    if ! (ac_login "$TEST_ADMIN_EMAIL" "$password" >/dev/null 2>&1); then
        as_record FAIL "admin login" "login failed on the offline stack"
        return 0
    fi
    ac_login "$TEST_ADMIN_EMAIL" "$password" >/dev/null 2>&1
    if ! fid="$(ac_upload_file "$OI_SAMPLE")"; then
        as_record FAIL "upload accepted" "$(basename "$OI_SAMPLE")"
        return 0
    fi
    as_record PASS "upload accepted" "$fid"
    if ! (ac_wait_for_file_status "$fid" "${OT_OFFLINE_FILE_TIMEOUT_S:-900}" >/dev/null 2>&1); then
        as_record FAIL "transcription reached COMPLETED" "file $fid"
        return 0
    fi
    as_record PASS "transcription reached COMPLETED" "$fid"
    segs="$(ac_segment_count "$fid")"
    as_assert_ge "transcript has segments" "$segs" 1
    for i in $(seq 1 20); do
        hits="$(ac_search "$OI_SEARCH_TERM" | python3 -c 'import sys,json
d=json.load(sys.stdin)
print(d.get("total", len(d.get("results") or d.get("items") or [])) if isinstance(d, dict) else len(d))' 2>/dev/null || echo 0)"
        [[ "$hits" =~ ^[0-9]+$ ]] || hits=0
        ((hits >= 1)) && break
        sleep 3
    done
    as_assert_ge "search finds the uploaded file" "$hits" 1
}

phase_07_feature_checks() {
    oi_use_stack_api
    fc_check_schema_and_head
    fc_check_neural_index
}

phase_08_summary() {
    oi_events_stop
    oi_check_no_pulls "$OI_PACKAGE"
    OI_EXIT=0
    as_summary | tee -a "$TEST_REPORT_FILE" || OI_EXIT=$?
}

# oi_step N -- run phase N once (resumable: a finished phase's marker skips it unless --force). The
#   phases are called by name in the case, so no phase is invisible to the dead-code guard.
oi_step() {
    local n="$1"
    if phase_check "$n"; then
        echo "[skip] phase $n already complete"
        return 0
    fi
    PHASE_T0=$SECONDS
    case "$n" in
        00) phase_00_preflight ;;
        01) phase_01_build_package ;;
        02) phase_02_install_no_network ;;
        03) phase_03_image_ids ;;
        04) phase_04_start_internal_stack ;;
        05) phase_05_wait_healthy ;;
        06) phase_06_pipeline ;;
        07) phase_07_feature_checks ;;
        08) phase_08_summary ;;
    esac
    phase_done "$n"
}

oi_dry_run() {
    cat <<EOF
offline-install dry run (namespace $OT_SCENARIO_NS, nothing is touched)
  test root:  $TEST_ROOT
  1. build    $([[ $DO_BUILD == 1 ]] && echo "scripts/build/build-offline-package.sh --local ${OI_VERSION:-offline-rehearsal} (OFFLINE_MODEL_CACHE_SOURCE=${OFFLINE_MODEL_CACHE_SOURCE:-<unset>})" || echo "skipped: package $OI_PACKAGE")
  2. install  helper container, --network none, socket mounted, package read-only,
              OT_INSTALL_DIR=$INSTALL_DIR, runs /package/install.sh
  3. record   a docker events stream (pull and load) from the install to the end, compared with the package images
  4. start    docker compose -p $OT_SCENARIO_NS (base, offline, $(basename "$OI_OVERLAY")) up -d --pull never
  5. check    upload $(basename "$OI_SAMPLE"), COMPLETED, segments, search "$OI_SEARCH_TERM", schema, neural index
  6. cleanup  only $OT_SCENARIO_NS resources; install tree removed from inside a helper
EOF
}

oi_main() {
    while (($# > 0)); do
        case "$1" in
            --package)
                OI_PACKAGE="${2:?--package needs a directory}"
                shift
                ;;
            --build) DO_BUILD=1 ;;
            --version)
                OI_VERSION="${2:?--version needs a value}"
                shift
                ;;
            --gpu) USE_GPU=1 ;;
            --cleanup) DO_CLEANUP=1 ;;
            --force) DO_FORCE=1 ;;
            --dry-run) DO_DRY_RUN=1 ;;
            --yes) export OT_RELEASE_TEST_YES=1 ;;
            --help | -h)
                oi_usage
                return 0
                ;;
            *)
                echo "unknown arg: $1" >&2
                return 2
                ;;
        esac
        shift
    done
    if ((DO_BUILD == 0 && DO_CLEANUP == 0)) && [[ -z "$OI_PACKAGE" ]]; then
        echo "need --package DIR or --build" >&2
        return 2
    fi
    ((DO_BUILD == 1)) && OI_PACKAGE="${OI_PACKAGE:-<built by --build>}"
    if ((DO_DRY_RUN == 1)); then
        oi_dry_run
        return 0
    fi
    if ((DO_CLEANUP == 1)); then
        oi_cleanup
        return 0
    fi

    PHASE_DIR="$TEST_ROOT/.phase"
    mkdir -p "$PHASE_DIR"
    TEST_ASSERT_LEDGER="$PHASE_DIR/assertions.ledger"
    export TEST_ASSERT_LEDGER
    ((DO_FORCE == 0)) || rm -f "$TEST_ASSERT_LEDGER"
    OI_CLIENT_IMAGE="" OI_EXIT=0
    oi_step 00
    oi_step 01
    [[ ! -f "$TEST_ROOT/package-path" ]] || OI_PACKAGE="$(<"$TEST_ROOT/package-path")"
    oi_step 02
    oi_step 03
    oi_step 04
    [[ -n "$OI_CLIENT_IMAGE" || ! -f "$TEST_ROOT/client-image" ]] || OI_CLIENT_IMAGE="$(<"$TEST_ROOT/client-image")"
    oi_step 05
    [[ -n "$OI_CLIENT_IMAGE" ]] || OI_CLIENT_IMAGE="$(<"$TEST_ROOT/client-image")"
    oi_step 06
    oi_step 07
    oi_step 08
    echo "Report: $TEST_REPORT_FILE. Tear down with: $0 --cleanup"
    return "$OI_EXIT"
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    oi_main "$@"
fi
