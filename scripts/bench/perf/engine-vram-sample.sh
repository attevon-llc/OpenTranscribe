#!/bin/bash
# Sample per-card and per-process GPU memory while the engine runs, to measure the engine's peak VRAM.
#
# Usage: scripts/bench/perf/engine-vram-sample.sh --out FILE [--phase-file F] [--seconds N] [--interval S]
#
#   --out FILE      TSV to append to (a header is written when the file is empty or missing). Required
#   --phase-file F  a file whose first line is the phase label, re-read every tick (default: label "-")
#   --seconds N     stop after N seconds (default 1800; always bounded)
#   --interval S    seconds between ticks (default 5)
#   -h, --help
#
# Columns: ts, phase, kind (gpu = one row per card, app = one row per compute process), idx_or_pid,
# mib, container (the container found through /proc/<pid>/cgroup, "?" when none matches).
#
# What it feeds: LAZY_CLASS_SLOT_MIB in scripts/lib/gpu_slots.py (the slot of a card under 20 GiB) is the
# peak engine MiB (the largest `app` row of the engine container over a full run) x 1.2. Re-run it on that
# card class whenever its model set changes, then update the value there (OT_ENGINE_SLOT_MIB overrides
# every class's slot for one run).
#
# OT_PROC_ROOT overrides /proc (tests only).
#
# Exit: 0 done, 2 misuse, 4 nvidia-smi missing (nothing measured).
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../../lib/log.sh
source "$here/../../lib/log.sh"

usage() { sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed '$d' | sed 's/^# \{0,1\}//'; }

out="" phase_file="" seconds=1800 interval=5
while (($#)); do
    case "$1" in
        --out)
            out="${2:?--out needs a file}"; shift 2
            ;;
        --phase-file)
            phase_file="${2:?--phase-file needs a file}"; shift 2
            ;;
        --seconds)
            seconds="${2:?--seconds needs a number}"; shift 2
            ;;
        --interval)
            interval="${2:?--interval needs a number}"; shift 2
            ;;
        -h | --help)
            usage; exit 0
            ;;
        *)
            usage >&2; exit 2
            ;;
    esac
done
[[ -n "$out" ]] || {
    usage >&2; exit 2
}
[[ "$seconds" =~ ^[0-9]+$ && "$interval" =~ ^[0-9]+([.][0-9]+)?$ ]] || {
    log_error "--seconds and --interval take numbers"; exit 2
}
command -v nvidia-smi >/dev/null 2>&1 || {
    log_error "nvidia-smi not found: nothing measured"; exit 4
}

[[ -s "$out" ]] || printf 'ts\tphase\tkind\tidx_or_pid\tmib\tcontainer\n' >"$out"

container_of() {
    local id
    id="$(grep -Eo '[0-9a-f]{64}' "${OT_PROC_ROOT:-/proc}/$1/cgroup" 2>/dev/null | head -1 || true)"
    [[ -n "$id" ]] || return 0
    docker ps --no-trunc --format '{{.ID}} {{.Names}}' 2>/dev/null | awk -v id="$id" '$1 == id {print $2; exit}'
}

end=$((SECONDS + seconds))
while ((SECONDS < end)); do
    ts="$(date +%H:%M:%S)"
    phase="-"
    [[ -z "$phase_file" ]] || phase="$(head -n1 "$phase_file" 2>/dev/null || true)"
    nvidia-smi --query-gpu=index,memory.used --format=csv,noheader,nounits |
        while IFS=', ' read -r idx mib; do
            printf '%s\t%s\tgpu\t%s\t%s\t-\n' "$ts" "$phase" "$idx" "$mib"
        done >>"$out"
    nvidia-smi --query-compute-apps=pid,used_memory --format=csv,noheader,nounits |
        while IFS=', ' read -r pid mib; do
            [[ -n "$pid" ]] || continue
            name="$(container_of "$pid")"
            printf '%s\t%s\tapp\t%s\t%s\t%s\n' "$ts" "$phase" "$pid" "$mib" "${name:-?}"
        done >>"$out"
    sleep "$interval"
done
