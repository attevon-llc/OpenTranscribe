#!/bin/bash
#
# Smoke check of the engine's model matrix on an already-running stack (pipeline leg 2e). Starts nothing.
#
# WHAT THIS CHECKS
# -----------------
# The release legs only run whisper-large-v3-turbo. This runs the smaller Whisper models (tiny, base,
# small, small.en, medium, distil-large-v3) and Parakeet TDT 0.6B v2 and v3 end to end on the stack's
# card: backend/tests/integration/test_engine_model_matrix.py transcribes fox_speech.wav with each,
# asserts the transcript is the sentence within the model's word-error bound, the engine's GPU
# profile is the one this card gets, and the model's VRAM lease stayed within the profile budget.
# The list, the bounds and the paths are scripts/lib/model_matrix.py.
#
# NOT MEASURED, never a pass: a model whose set is not in the host cache (the optional Whisper sets
# need OT_ENGINE_OPTIONAL_SETS at provisioning) is reported by name with the repository's own
# provisioning command, and the other models still run. Nothing is downloaded here: no internet
# before publish, so the bytes come from this host's verified engine cache or the loopback mirror
# (scripts/release-tests/lib/model-mirror.py). A model that is provisioned but fails to start or
# serve, or answers with garbage, FAILS with the engine's own error.
#
# Usage:
#   scripts/test/model-matrix-smoke.sh [--fresh NAME | --project P | --stock]
#   scripts/test/model-matrix-smoke.sh --preflight      # cache and card check only (exit 4 when no model is
#                                                       # present or the card has no profile); touches no stack
#
# The card is the first of OT_PIPELINE_GPU_CARDS (else ENGINE_GPU_DEVICE_ID, else 1); the cache is
# OT_MODEL_MATRIX_CACHE, else <MODEL_CACHE_DIR>/engine.
# Overrides, for tests only: OT_MODEL_MATRIX_CARD_NAME (instead of nvidia-smi), OT_MODEL_MATRIX_PYTEST,
# OT_MODEL_MATRIX_SKIP_STACK=1 (do not resolve a stack: the pytest stand-in needs none).
#
# Exit codes: 0 pass, 1 a model failed, 4 NOT MEASURED (a model or the card's profile is unknown, no
# stack), 2 misuse.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
MATRIX=("python3" "$REPO_ROOT/scripts/lib/model_matrix.py")

usage() { sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed '$d; s/^# \{0,1\}//'; }

PREFLIGHT=0
TARGET_ARGS=()
while (($# > 0)); do
    case "$1" in
        --preflight) PREFLIGHT=1 ;;
        --fresh | --project)
            TARGET_ARGS=("$1" "${2:?$1 needs a value}"); shift
            ;;
        --stock) TARGET_ARGS=(--stock) ;;
        -h | --help)
            usage; exit 0
            ;;
        *)
            echo "unknown option: $1" >&2; exit 2
            ;;
    esac
    shift
done

# shellcheck source=scripts/lib/model-cache-dir.sh
source "$REPO_ROOT/scripts/lib/model-cache-dir.sh"

CACHE="${OT_MODEL_MATRIX_CACHE:-$(resolve_model_cache_dir "$REPO_ROOT")/engine}"

# The models the cache holds, and the report (with the provisioning command) for those it does not.
PRESENT="$("${MATRIX[@]}" present --cache "$CACHE")"
REPORT_RC=0
REPORT="$("${MATRIX[@]}" plan --cache "$CACHE")" || REPORT_RC=$?
echo "model cache: $CACHE"
echo "$REPORT"
if [[ -z "$PRESENT" ]]; then
    echo "NOT MEASURED: no model of the matrix is provisioned in $CACHE" >&2
    exit 4
fi

# The card and the profile the engine must report for it.
CARD="${OT_PIPELINE_GPU_CARDS-}"
CARD="${CARD%% *}"
CARD="${CARD:-${ENGINE_GPU_DEVICE_ID:-1}}"
if [[ -n "${OT_MODEL_MATRIX_CARD_NAME:-}" ]]; then
    CARD_NAME="$OT_MODEL_MATRIX_CARD_NAME"
else
    command -v nvidia-smi >/dev/null 2>&1 || {
        echo "NOT MEASURED: nvidia-smi is unavailable, so the card's profile cannot be named" >&2; exit 4
    }
    CARD_NAME="$(nvidia-smi --query-gpu=name --format=csv,noheader -i "$CARD")" || {
        echo "NOT MEASURED: nvidia-smi cannot read card $CARD" >&2; exit 4
    }
fi
PROFILE_RC=0
PROFILE="$("${MATRIX[@]}" profile --card-name "$CARD_NAME")" || PROFILE_RC=$?
((PROFILE_RC == 0)) || exit "$PROFILE_RC"
echo "card $CARD: $CARD_NAME -> profile $PROFILE"
# A partial cache is not a reason to spend no card: the present models run, the verdict stays 4.
[[ "$PREFLIGHT" == 0 ]] || exit 0

if [[ "${OT_MODEL_MATRIX_SKIP_STACK:-}" != 1 ]]; then
    # shellcheck source=scripts/lib/stack-target.sh
    source "$REPO_ROOT/scripts/lib/stack-target.sh"
    # shellcheck source=scripts/lib/gate-engine-env.sh
    source "$REPO_ROOT/scripts/lib/gate-engine-env.sh"
    st_rc=0
    st_target --no-banner ${TARGET_ARGS[@]+"${TARGET_ARGS[@]}"} || st_rc=$?
    ((st_rc == 0)) || {
        echo "NOT MEASURED: no stack resolved (stack-target exit $st_rc)" >&2; exit 4
    }
    [[ -n "$(st_container ot-engine)" ]] || {
        echo "NOT MEASURED: no running ot-engine container in project $ST_PROJECT" >&2; exit 4
    }
    while IFS='=' read -r name value; do
        [[ -n "$name" ]] && export "$name=$value"
    done < <(gate_engine_env)
fi

export OT_MODEL_MATRIX_MODELS="$PRESENT"
export OT_MODEL_MATRIX_EXPECT_PROFILE="$PROFILE"
read -r -a PYTEST <<<"${OT_MODEL_MATRIX_PYTEST:-$REPO_ROOT/backend/venv/bin/python -m pytest}"
LOG="$(mktemp)"
trap 'rm -f "$LOG"' EXIT
pytest_rc=0
(cd "$REPO_ROOT/backend" && "${PYTEST[@]}" -o addopts= -p no:cacheprovider -m model_matrix \
    tests/integration/test_engine_model_matrix.py -v -rA --tb=short) 2>&1 | tee "$LOG" || pytest_rc=${PIPESTATUS[0]}
# Every present model must have PASSED: a skip or an empty selection is not a measurement.
if ((pytest_rc == 0)); then
    passed="$(grep -Ec '^PASSED .*test_model_transcribes' "$LOG" || true)"
    wanted="$(tr ',' '\n' <<<"$PRESENT" | grep -c .)"
    if grep -Eq '[0-9]+ skipped|no tests ran' "$LOG" || ((passed != wanted)); then
        echo "NOT MEASURED: $passed of $wanted models passed and the run skipped or ran nothing" >&2
        exit 4
    fi
elif ((pytest_rc == 5)); then
    echo "NOT MEASURED: pytest collected no model_matrix test" >&2
    exit 4
else
    exit 1
fi
if ((REPORT_RC != 0)); then
    echo "NOT MEASURED: the present models passed; the others are not provisioned (see above)" >&2
    exit 4
fi
echo "model matrix: every model passed"
