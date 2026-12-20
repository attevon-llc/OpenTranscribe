#!/bin/bash
#
# scripts/lib/gate-container.sh — run the gate's backend pytest phases INSIDE the stack's own
# backend image instead of backend/venv. Sourced by run-integration-tests.sh; installs no trap.
#
# WHY: backend/venv is Python 3.12 on the host's Ubuntu ffmpeg with an empty GLiNER cache; the
# image is Python 3.13, ffmpeg built by backend/docker/ffmpeg.sh, and the worker model caches.
# Gate reds that only the host produced (a media classification test on host ffmpeg, GLiNER
# weights absent) tested a program nobody ships. In container mode every pytest phase runs on
# the shipped environment; host mode stays for quick local loops (--host-venv).
#
#   gc_setup container|host BACKEND_CONTAINER
#     sets PYTEST_PY (the interpreter every pytest phase invokes) and GPU_ENV (an `env` prefix
#     given ONLY to GPU phases). Container mode resolves the image the stack's backend runs,
#     refuses one older than the checkout's environment files, builds the gate test image once
#     (skipped when its inputs label already matches) and exports the OT_GC_* configuration
#     scripts/test/gate-container-python.sh reads. Returns non-zero, with the reason, on refusal.
#
# The image: backend/Dockerfile.test --target gate over the stack's own image tag
# (opentranscribe-backend:latest, :otfresh-<name>, ...), tagged
# opentranscribe-backend-test:gate-<that tag>. Never `:latest` of the test repo, which
# run-diarization-gpu-tests.sh owns. Detail: scripts/notes/dev-test-gate.md.

_GC_LIB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/lib/compose-labels.sh
source "$_GC_LIB_DIR/compose-labels.sh" # cl_compose_labels, cl_blank_label_args
GC_TEST_REPO="opentranscribe-backend-test"
GC_INPUT_LABEL="org.opentranscribe.gate.inputs"
# Files that decide the shipped ENVIRONMENT (not the code, which is bind-mounted). An image
# whose copies differ from the checkout's was built before them and is refused.
GC_ENV_FILES=(requirements.txt docker/ffmpeg.sh)

# gc_test_tag BASE_REF -> the gate image tag for a base image reference.
gc_test_tag() {
    local t="${1##*/}"
    t="${t//[^A-Za-z0-9_.-]/-}"
    printf '%s:gate-%.100s\n' "$GC_TEST_REPO" "$t"
}

# gc_valid_gpu IDS -> 0 for a comma list of device ordinals that never names GPU 0.
gc_valid_gpu() {
    local d ids=()
    [[ "$1" =~ ^[0-9]+(,[0-9]+)*$ ]] || return 1
    IFS=, read -r -a ids <<<"$1"
    for d in "${ids[@]}"; do
        ((10#$d != 0)) || return 1
    done
}

# gc_inputs_hash ROOT BASE_ID -> sha256 over everything the gate image is built from, this file
# and compose-labels.sh included: they hold the build recipe (gc_build's flags), so changing
# either rebuilds the image.
gc_inputs_hash() {
    local root=$1 base_id=$2 out
    out="$({
        printf '%s\n' "$base_id"
        cat "$root/backend/Dockerfile.test" "$root/backend/requirements-test.txt" \
            "$root/backend/requirements-dev.txt" "$_GC_LIB_DIR/gate-container.sh" \
            "$_GC_LIB_DIR/compose-labels.sh"
    } | sha256sum)" || return 1
    printf '%s\n' "${out%% *}"
}

# gc_check_base ROOT BASE_REF -> 0 when the image runs as uid 1000 (the host uid that owns the
# checkout, so files the tests write stay the owner's) and ships the checkout's GC_ENV_FILES.
gc_check_base() {
    local root=$1 base=$2 out line img_sum file host_sum rc=0 uid
    local blank=()
    # The stack's own image carries its compose project; this probe container must not claim it.
    cl_blank_label_args blank "$base" || {
        echo "gate-container: cannot read the labels of $base" >&2
        return 1
    }
    out="$(docker run --rm --name "otgate-basecheck-$$" --network none "${blank[@]}" \
        --entrypoint sh "$base" -c \
        'id -u; cd /app && sha256sum "$@" 2>/dev/null; true' sh "${GC_ENV_FILES[@]}")" || {
            echo "gate-container: cannot run $base to inspect it" >&2
            return 1
        }
    uid="${out%%$'\n'*}"
    if [[ "$uid" != "$(id -u)" ]]; then
        echo "gate-container: $base runs as uid $uid but you are uid $(id -u); files the tests" \
            "write into the checkout would change owner. Use --host-venv on this host." >&2
        return 1
    fi
    for file in "${GC_ENV_FILES[@]}"; do
        img_sum=""
        while IFS= read -r line; do
            [[ "$line" == *"  $file" ]] && img_sum="${line%% *}"
        done <<<"$out"
        [[ -n "$img_sum" ]] || continue
        host_sum="$(sha256sum "$root/backend/$file")"
        if [[ "$img_sum" != "${host_sum%% *}" ]]; then
            echo "gate-container: $base ships a different backend/$file than this checkout," \
                "so it is not the environment this code ships in. Rebuild it:" \
                "./opentr.sh rebuild-backend (or start --fresh NAME --build)." >&2
            rc=1
        fi
    done
    return "$rc"
}

# gc_build ROOT BASE_REF TAG -> build the gate image unless TAG already carries this run's
# inputs hash. One build per gate run; never per phase.
#
# ⚠️ Compose stamps the image it builds with com.docker.compose.project/service/version, and a
# FROM inherits them, so every gate container used to carry `project=otfresh-<name>`,
# `service=backend`. Every label lookup in this repo (stack_core.verify_isolation, st_container,
# compose-project.sh, the artifact sweep) then counted the TEST container as part of the stack:
# the first container run failed every phase with WRONG_PROJECT(21) naming it. Docker cannot
# delete an inherited label, so each one is overridden with an empty value (an empty project is
# "not a compose container" to every reader), and gc_assert_not_a_stack_member re-checks.
# The helper (cl_blank_label_args) is shared with every other throwaway container that runs a
# locally built stack image: scripts/lib/compose-labels.sh.
gc_build() {
    local root=$1 base=$2 tag=$3 base_id hash have
    local blank=()
    base_id="$(docker image inspect --format '{{.Id}}' "$base")" || return 1
    hash="$(gc_inputs_hash "$root" "$base_id")" || return 1
    have="$(docker image inspect --format "{{index .Config.Labels \"$GC_INPUT_LABEL\"}}" "$tag" 2>/dev/null)" || have=""
    if [[ "$have" == "$hash" ]]; then
        echo "gate image: $tag is current (inputs ${hash:0:12}), not rebuilt"
        return 0
    fi
    cl_blank_label_args blank "$base" || return 1
    echo "gate image: building $tag from $base (inputs ${hash:0:12})"
    docker build -f "$root/backend/Dockerfile.test" --target gate \
        --build-arg "BASE_IMAGE=$base" "${blank[@]}" --label "$GC_INPUT_LABEL=$hash" \
        -t "$tag" "$root/backend"
}

# gc_assert_not_a_stack_member TAG -> 1 when the gate image still claims a compose project.
gc_assert_not_a_stack_member() {
    local left
    left="$(cl_compose_labels "$1")" || return 1
    if [[ -n "$left" ]]; then
        echo "gate-container: $1 still carries compose labels (${left//$'\n'/ }); its containers" \
            "would be counted as members of the stack under test. Refusing to run it." >&2
        return 1
    fi
}

# gc_engine_card BACKEND_CONTAINER -> the card ordinal(s) the engine container of the backend's
# compose project reserves (compose `device_ids`, as docker records them in HostConfig), or
# nothing when the project has no engine on a GPU. A container handed one card sees only that
# card's processes, so the live placement checks (tests/integration/test_engine_live.py,
# scripts/engine/engine-smoke.sh) can find the engine only from a container given ITS card.
gc_engine_card() {
    local project engine ids
    project="$(docker inspect --format '{{index .Config.Labels "com.docker.compose.project"}}' "$1" 2>/dev/null)" || return 1
    [[ -n "$project" ]] || return 1
    engine="$(docker ps -q --filter "label=com.docker.compose.project=$project" \
        --filter "label=com.docker.compose.service=ot-engine" 2>/dev/null | head -n 1)"
    [[ -n "$engine" ]] || return 1
    ids="$(docker inspect --format '{{range .HostConfig.DeviceRequests}}{{join .DeviceIDs ","}}{{end}}' "$engine" 2>/dev/null)" || return 1
    [[ -n "$ids" ]] || return 1
    printf '%s\n' "$ids"
}

# gc_setup RUNTIME BACKEND_CONTAINER  (uses the caller's PROJECT_ROOT, VENV_PY, GATE_ARTIFACT_DIR)
# The GPU phases get GATE_GPU_DEVICE when set; else the card the stack's engine runs on (a shard
# on GPU 2 was tested from a container holding GPU 1, which cannot see its engine); else GPU 1.
gc_setup() {
    local runtime=$1 backend=$2 gpu="${GATE_GPU_DEVICE:-}" base running tag_id tag mcd common
    GPU_ENV=()
    if [[ "$runtime" == "host" ]]; then
        PYTEST_PY="$VENV_PY"
        echo "pytest runtime: host venv ($PYTEST_PY) — quick loop only; not the shipped environment"
        return 0
    fi
    [[ "$runtime" == "container" ]] || {
        echo "gate-container: unknown runtime '$runtime'" >&2; return 2
    }
    if [[ -n "$gpu" ]] && ! gc_valid_gpu "$gpu"; then
        echo "gate-container: GATE_GPU_DEVICE='$gpu' refused (device ordinals, never GPU 0)" >&2
        return 2
    fi
    [[ -n "$backend" ]] || {
        echo "gate-container: the stack has no backend container" >&2; return 1
    }
    if [[ -z "$gpu" ]]; then
        gpu="$(gc_engine_card "$backend")" || gpu=1
        if ! gc_valid_gpu "$gpu"; then
            echo "gate-container: the stack's engine reserves '$gpu', which is not a device" \
                "ordinal other than GPU 0; set GATE_GPU_DEVICE (never 0)" >&2
            return 2
        fi
    fi
    base="$(docker inspect --format '{{.Config.Image}}' "$backend")" || return 1
    running="$(docker inspect --format '{{.Image}}' "$backend")" || return 1
    tag_id="$(docker image inspect --format '{{.Id}}' "$base" 2>/dev/null)" || tag_id=""
    if [[ "$tag_id" != "$running" ]]; then
        echo "gate-container: WARNING $backend runs an older build than $base now names;" \
            "the tests use $base (the newer build). Recreate the stack to align them." >&2
    fi
    gc_check_base "$PROJECT_ROOT" "$base" || return 1
    tag="$(gc_test_tag "$base")"
    gc_build "$PROJECT_ROOT" "$base" "$tag" || return 1
    gc_assert_not_a_stack_member "$tag" || return 1
    # shellcheck source=scripts/lib/model-cache-dir.sh
    source "$_GC_LIB_DIR/model-cache-dir.sh"
    mcd="$(resolve_model_cache_dir "$PROJECT_ROOT")"
    require_model_cache_dir "$mcd" || return 1
    common="$(git -C "$PROJECT_ROOT" rev-parse --path-format=absolute --git-common-dir 2>/dev/null)" || common=""
    export OT_GC_IMAGE="$tag" OT_GC_ROOT="$PROJECT_ROOT" OT_GC_MODEL_CACHE_DIR="$mcd"
    export OT_GC_GIT_COMMON_DIR="$common" OT_GC_EXTRA_MOUNTS=""
    OT_GC_DOCKER_GID="$(stat -c %g /var/run/docker.sock 2>/dev/null)" || OT_GC_DOCKER_GID=""
    export OT_GC_DOCKER_GID
    case "$GATE_ARTIFACT_DIR" in
        /tmp/* | "$PROJECT_ROOT"/*) ;;
        *) OT_GC_EXTRA_MOUNTS="$(realpath -m -- "$GATE_ARTIFACT_DIR")" ;;
    esac
    PYTEST_PY="$PROJECT_ROOT/scripts/test/gate-container-python.sh"
    GPU_ENV=(env "OT_GC_GPU=$gpu")
    echo "pytest runtime: container $tag via $PYTEST_PY (GPU phases only: ${GPU_ENV[*]})"
}
