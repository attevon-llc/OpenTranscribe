#!/bin/bash
# One command: the preliminary engine speed benchmark on the running dev stack.
#
#   scripts/bench/prelim-speed.sh [--label NAME] [--gpu N] [--files ID,ID,...] [--fresh NAME] [--min-xrt N]
#
# Stages the six AMI test recordings (CC BY 4.0; the same set the earlier speed notes used) into
# the engine's scratch volume through the backend container, runs them solo and then all at once
# through the running engine (scripts/bench/wn_oracle/engine_baseline3.py run, the app's own job
# request), writes a report under .claude/work/benchmarks/ and appends one row to
# .claude/work/benchmarks/prelim-speed-ledger.tsv (date, commit, wall, times real time, VRAM,
# host load), then removes what it staged. Reads nothing in the library and writes nothing to it.
# --fresh NAME targets the stack of compose project otfresh-NAME (the release pipeline's speed leg,
# scripts/test/smoke-on-built.sh speed) instead of the first running dev stack. --min-xrt N (default
# 150; 0 turns the check off) makes it exit 5, NOT MEASURED, when the solo times real time is below N
# (measured 224-226x solo on the RTX 3080 Ti, 252x concurrent). Exit 1: the run failed. A missing
# AMI recording is also exit 5; --check-audio only checks the recordings (no stack is touched).
# It does not stop or restart anything. It never uses GPU 0.
#
# For the model-size / accuracy / speed matrix use the ladder (scripts/notes/model-ladder.md);
# for long-run behaviour the soak tools (scripts/notes/soak-watch-source.md).
set -euo pipefail
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$REPO_ROOT"
MAIN_ROOT="$(git worktree list --porcelain | sed -n '1s/^worktree //p')"
label=prelim gpu=1 files="IS1009a,ES2004a,TS3003a,EN2002b,IS1009c,IS1009d" fresh="" min_xrt=150 check_audio=0
while [ $# -gt 0 ]; do
    case "$1" in
        --label)
            label="$2"; shift 2
            ;;
        --gpu)
            gpu="$2"; shift 2
            ;;
        --files)
            files="$2"; shift 2
            ;;
        --fresh)
            fresh="$2"; shift 2
            ;;
        --min-xrt)
            min_xrt="$2"; shift 2
            ;;
        --check-audio)
            check_audio=1; shift
            ;;
        -h | --help)
            sed -n '2,/^set -euo/p' "$0" | sed -e '/^set -euo/d' -e 's/^# \{0,1\}//'; exit 0
            ;;
        *)
            echo "unknown option: $1" >&2; exit 2
            ;;
    esac
done
[ "$gpu" != 0 ] || {
    echo "GPU 0 is never used" >&2; exit 2
}
AMI_DIR="${AMI_AUDIO_DIR:-/mnt/nas/datasets/speech/ami/audio}"
# NOT MEASURED, not a failure: the licensed-data-free AMI set is a host dataset, absent on some hosts.
for id in ${files//,/ }; do
    [ -f "$AMI_DIR/$id.Mix-Headset.wav" ] || {
        echo "NOT MEASURED: missing recording $AMI_DIR/$id.Mix-Headset.wav (set AMI_AUDIO_DIR)" >&2; exit 5
    }
done
[ "$check_audio" = 0 ] || exit 0
PY="$MAIN_ROOT/backend/venv/bin/python"
[ -x "$PY" ] || {
    echo "backend venv missing: $PY" >&2; exit 2
}

# shellcheck source=scripts/cli/opentr-fresh.sh
source "$REPO_ROOT/scripts/cli/opentr-fresh.sh"
secret_file="$MAIN_ROOT/secrets/ot_engine_internal_secret"
project_filter=()
if [ -n "$fresh" ]; then
    project_filter=(--filter "label=com.docker.compose.project=$(fresh_project_name "$fresh")")
    secret_file="$REPO_ROOT/$FRESH_OVERLAY_DIR/$(fresh_sanitize_name "$fresh")/engine/ot_engine_internal_secret"
fi
svc() { docker ps "${project_filter[@]}" --filter "label=com.docker.compose.service=$1" --format '{{.Names}}' | head -1; }
engine="$(svc ot-engine)"
backend="$(svc backend)"
if [ -z "$engine" ] || [ -z "$backend" ]; then
    echo "stack not running (${fresh:+fresh $fresh; }./opentr.sh start dev${fresh:+ --fresh $fresh})" >&2; exit 1
fi
[ -f "$secret_file" ] || {
    echo "engine secret missing: $secret_file" >&2; exit 1
}
if [ -n "$fresh" ]; then
    # A fresh stack was just started: wait (bounded) for models verified and loaded.
    ready=0
    for _ in $(seq 1 60); do
        if docker exec "$engine" ot-engine healthcheck --ready >/dev/null 2>&1; then
            ready=1; break
        fi
        sleep 5
    done
    [ "$ready" = 1 ] || {
        echo "engine of fresh $fresh not ready after 300 s" >&2; exit 1
    }
fi
engine_ip="$(docker inspect "$engine" --format '{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}' | awk '{print $1}')"
engine_pid="$(docker top "$engine" -eo pid,comm | awk '$2 ~ /ot-engine/ {print $1; exit}')"
[ -n "$engine_pid" ] || {
    echo "cannot find the engine process id" >&2; exit 1
}

stage=/scratch/opentranscribe/prelim-speed
out="$MAIN_ROOT/.claude/tmp/prelim-speed-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$out"
cleanup() {
    for id in ${files//,/ }; do docker exec "$backend" rm -f "$stage/$id.wav" || true; done
    docker exec "$backend" rmdir "$stage" 2>/dev/null || true
}
trap cleanup EXIT
docker exec "$backend" mkdir -p "$stage"
audio_args=() report_audio=()
for id in ${files//,/ }; do
    src="$AMI_DIR/$id.Mix-Headset.wav"
    [ -f "$src" ] || {
        echo "missing recording: $src" >&2; exit 1
    }
    docker cp "$src" "$backend:$stage/$id.wav"
    audio_args+=(--audio "$id=$stage/$id.wav")
    report_audio+=(--audio "$id=$src")
done
docker exec -u root "$backend" sh -c "chmod 755 $stage && chmod 644 $stage/*"

load_start="$(awk '{print $1}' /proc/loadavg)"
CUDA_DEVICE_ORDER=PCI_BUS_ID "$PY" scripts/bench/wn_oracle/engine_baseline3.py run \
    --grpc "$engine_ip:8711" --secret-file "$secret_file" \
    --gpu "$gpu" --engine-pid "$engine_pid" "${audio_args[@]}" --out "$out/run" >"$out/run.log" 2>&1 ||
    {
        echo "benchmark run failed; see $out/run.log" >&2; exit 1
    }
load_end="$(awk '{print $1}' /proc/loadavg)"

bench_dir="$MAIN_ROOT/.claude/work/benchmarks"
"$PY" scripts/bench/prelim_speed_report.py --run-dir "$out/run" "${report_audio[@]}" \
    --label "$label" --commit "$(git rev-parse --short HEAD)" --date "$(date +%F)" \
    --load-start "$load_start" --load-end "$load_end" \
    --report "$bench_dir/prelim-speed-$(date +%Y%m%d-%H%M%S).md" --ledger "$bench_dir/prelim-speed-ledger.tsv" --min-xrt "$min_xrt"
