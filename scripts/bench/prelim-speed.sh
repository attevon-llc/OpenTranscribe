#!/bin/bash
# One command: the preliminary engine speed benchmark on the running dev stack.
#
#   scripts/bench/prelim-speed.sh [--label NAME] [--gpu N] [--files ID,ID,...]
#
# Stages the six AMI test recordings (CC BY 4.0; the same set the earlier speed notes used) into
# the engine's scratch volume through the backend container, runs them solo and then all at once
# through the running engine (scripts/bench/wn_oracle/engine_baseline3.py run, the app's own job
# request), writes a report under .claude/work/benchmarks/ and appends one row to
# .claude/work/benchmarks/prelim-speed-ledger.tsv (date, commit, wall, times real time, VRAM,
# host load), then removes what it staged. Reads nothing in the library and writes nothing to it.
# It does not stop or restart anything. It never uses GPU 0.
#
# For the model-size / accuracy / speed matrix use the ladder (scripts/notes/model-ladder.md);
# for long-run behaviour the soak tools (scripts/notes/soak-watch-source.md).
set -euo pipefail
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$REPO_ROOT"
MAIN_ROOT="$(git worktree list --porcelain | sed -n '1s/^worktree //p')"
label=prelim gpu=1 files="IS1009a,ES2004a,TS3003a,EN2002b,IS1009c,IS1009d"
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
PY="$MAIN_ROOT/backend/venv/bin/python"
[ -x "$PY" ] || {
    echo "backend venv missing: $PY" >&2; exit 2
}

svc() { docker ps --filter "label=com.docker.compose.service=$1" --format '{{.Names}}' | head -1; }
engine="$(svc ot-engine)"
backend="$(svc backend)"
[ -n "$engine" ] && [ -n "$backend" ] || {
    echo "dev stack not running (./opentr.sh start dev)" >&2; exit 1
}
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
    --grpc "$engine_ip:8711" --secret-file "$MAIN_ROOT/secrets/ot_engine_internal_secret" \
    --gpu "$gpu" --engine-pid "$engine_pid" "${audio_args[@]}" --out "$out/run" >"$out/run.log" 2>&1 ||
    {
        echo "benchmark run failed; see $out/run.log" >&2; exit 1
    }
load_end="$(awk '{print $1}' /proc/loadavg)"

bench_dir="$MAIN_ROOT/.claude/work/benchmarks"
"$PY" scripts/bench/prelim_speed_report.py --run-dir "$out/run" "${report_audio[@]}" \
    --label "$label" --commit "$(git rev-parse --short HEAD)" --date "$(date +%F)" \
    --load-start "$load_start" --load-end "$load_end" \
    --report "$bench_dir/prelim-speed-$(date +%Y%m%d-%H%M%S).md" --ledger "$bench_dir/prelim-speed-ledger.tsv"
