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
#      OFFLINE_MODEL_CACHE_SOURCE (required by --build: nothing is downloaded), OT_OFFLINE_READY_TIMEOUT_S.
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
TEST_ADMIN_PASSWORD="${TEST_ADMIN_PASSWORD:-password}"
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
    local docker_bin plugin image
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
        -e COMPOSE_PROJECT_NAME="$OT_SCENARIO_NS" -e OT_GPU="$USE_GPU" \
        --entrypoint bash "$image" -c "$1"
}

# oi_remove_install_dir -- empty the install directory from INSIDE a helper (its files are root-owned).
oi_remove_install_dir() {
    [[ "$INSTALL_DIR" == "$OT_TEST_RUNS_DIR/${OT_SCENARIO_NS}-"*/install ]] ||
        gr_die "refusing to empty '$INSTALL_DIR': not an $OT_SCENARIO_NS run's install directory"
    [[ -d "$INSTALL_DIR" ]] || return 0
    oi_helper_run 'find "$OT_INSTALL_DIR" -mindepth 1 -delete'
}

# oi_cleanup -- remove ONLY this namespace's resources: the install tree (inside a helper), then the
#   harness's labelled cleanup. Never `docker rmi`: the loaded images are the release's own build.
oi_cleanup() {
    local last
    if ((TEST_ROOT_DEFAULTED == 1)) && last="$(gr_last_test_root)" && [[ -n "$last" && -d "$last" ]]; then
        TEST_ROOT="$last"
        INSTALL_DIR="$TEST_ROOT/install"
    fi
    OI_PACKAGE="${OI_PACKAGE:-$TEST_ROOT}"
    oi_remove_install_dir
    gr_cleanup 0
}

# oi_pull_events SINCE -- one line per image pull the daemon saw from SINCE (epoch) until now.
oi_pull_events() {
    docker events --since "$1" --until "$(date +%s)" --filter type=image --filter event=pull \
        --format '{{.Time}} {{.Actor.Attributes.name}}'
}

# oi_check_no_pulls SINCE -- records PASS only with an empty event list. The window covers the whole
#   run on a daemon this scenario has to itself, so any pull is a failure, not only a package image.
oi_check_no_pulls() {
    local events
    if ! events="$(oi_pull_events "$1")"; then
        as_record FAIL "no image pulled during install and run" "docker events failed: pulls could not be ruled out"
        return 0
    fi
    printf '%s\n' "$events" >"$TEST_ROOT/pull-events.log"
    if [[ -n "$events" ]]; then
        as_record FAIL "no image pulled during install and run" "$(printf '%s' "$events" | head -n 5 | tr '\n' ';')"
    else
        as_record PASS "no image pulled during install and run"
    fi
}

# oi_package_images DIR -- "<tag> sha256:<config id>" for every image tar of the package, read from the
#   manifest.json inside each tar (docker save format), so the expected ids come from the package itself.
oi_package_images() {
    python3 -I - "$1/docker-images" <<'PY'
import json, sys, tarfile
from pathlib import Path

for tar_path in sorted(Path(sys.argv[1]).glob("*.tar")):
    with tarfile.open(tar_path) as tar:
        manifest = json.load(tar.extractfile("manifest.json"))
    for entry in manifest:
        config_id = entry["Config"].rsplit("/", 1)[-1].removesuffix(".json")
        for tag in entry.get("RepoTags") or []:
            print(f"{tag} sha256:{config_id}")
PY
}

# oi_check_image_ids DIR -- every image the package carries is loaded under the same id.
oi_check_image_ids() {
    local rows tag want have bad=0 n=0
    rows="$(oi_package_images "$1")" || rows=""
    if [[ -z "$rows" ]]; then
        as_record FAIL "loaded image ids match the package manifest" "no image tags read from $1/docker-images"
        return 0
    fi
    while read -r tag want; do
        n=$((n + 1))
        have="$(docker image inspect --format '{{.Id}}' "$tag" 2>/dev/null || true)"
        if [[ "$have" != "$want" ]]; then
            bad=$((bad + 1))
            as_record FAIL "image id matches the package: $tag" "package $want, daemon '${have:-missing}'"
        fi
    done <<<"$rows"
    ((bad > 0)) || as_record PASS "loaded image ids match the package manifest" "$n images"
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
    date +%s >"$TEST_ROOT/.pull-window-start"
}

phase_01_build_package() {
    ((DO_BUILD == 1)) || return 0
    [[ -n "${OFFLINE_MODEL_CACHE_SOURCE:-}" ]] || gr_die "--build needs OFFLINE_MODEL_CACHE_SOURCE (a provisioned model cache): nothing is downloaded"
    (cd "$REPO_ROOT" && printf 'n\n' | scripts/build/build-offline-package.sh --local "${OI_VERSION:-offline-rehearsal}") ||
        gr_die "build-offline-package.sh failed"
    OI_PACKAGE="$REPO_ROOT/offline-package-build/linux/opentranscribe-offline-v${OI_VERSION:-offline-rehearsal}"
    printf '%s\n' "$OI_PACKAGE" >"$TEST_ROOT/package-path"
}

phase_02_install_no_network() {
    [[ -x "$OI_PACKAGE/install.sh" ]] || gr_die "no install.sh in package '$OI_PACKAGE'"
    mkdir -p "$INSTALL_DIR"
    oi_helper_run 'yes y | /package/install.sh' ||
        as_record FAIL "install.sh ran to completion with no network" "see the installer output above"
}

phase_03_image_ids() {
    oi_check_image_ids "$OI_PACKAGE"
}

phase_04_start_internal_stack() {
    local files="-f docker-compose.yml -f deploy/compose/docker-compose.offline.yml"
    if ((USE_GPU == 1)); then files+=" -f deploy/compose/docker-compose.engine-gpu.yml"; fi
    files+=" -f deploy/compose/dev/docker-compose.offline-internal.yml"
    oi_helper_run "set -e; cd \"\$OT_INSTALL_DIR\"
source /ot-lib/compose-patch.sh
for f in docker-compose.yml deploy/compose/docker-compose.offline.yml; do cp_apply_name_patch \"\$f\" \"\$OT_SCENARIO_NS\"; done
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
    local fid="" hits=0 segs=0 i
    if ! (ac_login "$TEST_ADMIN_EMAIL" "$TEST_ADMIN_PASSWORD" >/dev/null 2>&1); then
        as_record FAIL "admin login" "login failed on the offline stack"
        return 0
    fi
    ac_login "$TEST_ADMIN_EMAIL" "$TEST_ADMIN_PASSWORD" >/dev/null 2>&1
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
    oi_check_no_pulls "$(<"$TEST_ROOT/.pull-window-start")"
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
  3. record   docker events --filter type=image --filter event=pull, compared with the package image ids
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
