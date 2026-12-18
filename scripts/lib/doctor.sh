#!/bin/bash
# `doctor` and `footprint`: the checks and commands opentranscribe.sh and opentr.sh share, and the
# host probe the installer's `--footprint auto` reads (plan 05, FP-4). Sourced, never run alone.
# Needs scripts/lib/footprint.sh sourced first, and read_env_value (scripts/lib/common.sh, or the
# manager's own fallback).
#
#   doctor_run <front end>                    every check, one fix printed per failed check;
#                                             returns 1 when one failed. Read-only.
#   footprint_command <front end> <restart function or ""> [set <name>]
#   footprint_logs_hint <front end> <service> <base compose file>   where an absorbed
#                                             service's queues run
#   footprint_auto_pick <ram GB> <GPU memory GB>   the largest footprint the host meets
#   host_ram_gb, host_vram_gb                 what the host has, empty when it cannot be read
#
# Bash 3.2: the installed manager runs on macOS's /bin/bash. The manager and the installer run
# under `set -e`, so a probe that may fail is always tested (`|| state=$?`), never left bare.

DOCTOR_COMPOSE_MIN=2.24.0
DOCTOR_MIN_FREE_GB="${DOCTOR_MIN_FREE_GB:-20}"

# The host's memory in whole GB, rounded down; empty when it cannot be read.
host_ram_gb() {
    local kb bytes
    if [ -r /proc/meminfo ]; then
        kb=$(awk '/^MemTotal:/ { print $2 }' /proc/meminfo)
        [ -n "$kb" ] && echo $((kb / 1024 / 1024))
    elif bytes=$(sysctl -n hw.memsize 2>/dev/null) && [ -n "$bytes" ]; then
        echo $((bytes / 1024 / 1024 / 1024))
    fi
    return 0
}

# The largest NVIDIA card's memory in whole GB; 0 with no NVIDIA card or driver.
host_vram_gb() {
    local mib
    command -v nvidia-smi >/dev/null 2>&1 || {
        echo 0; return 0
    }
    mib=$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits 2>/dev/null |
        awk '$1 + 0 > max { max = $1 + 0 } END { print int(max) }')
    echo $((${mib:-0} / 1024))
}

# The largest footprint whose min_ram_gb and min_vram_gb the host meets. A footprint with a
# threshold no run has measured (`unmeasured`, ruling R5) is never picked on a guess: when nothing
# measured fits, the answer is standard, today's layout. The reason goes to stderr.
footprint_auto_pick() {
    local ram="$1" vram="$2" names name min_ram min_vram skipped=""
    names=$(footprint_names) || return 2
    if [ -z "$ram" ]; then
        echo "footprint auto: standard (this host's memory could not be read)" >&2
        echo standard
        return 0
    fi
    # The data file lists the footprints smallest first; try the largest first.
    for name in $(printf '%s\n' "$names" | sed '1!G;h;$!d'); do
        min_ram=$(footprint_value "$name" min_ram_gb) || return 2
        min_vram=$(footprint_value "$name" min_vram_gb) || return 2
        if [ "$min_ram" = unmeasured ] || [ "$min_vram" = unmeasured ]; then
            skipped="$skipped $name"
            continue
        fi
        if awk -v h="$ram" -v n="$min_ram" -v hv="$vram" -v nv="$min_vram" \
            'BEGIN { exit !(h + 0 >= n + 0 && hv + 0 >= nv + 0) }'; then
            echo "footprint auto: $name (host: ${ram} GB memory, ${vram} GB GPU memory; $name needs ${min_ram} and ${min_vram})" >&2
            echo "$name"
            return 0
        fi
    done
    echo "footprint auto: standard (host: ${ram} GB memory, ${vram} GB GPU memory;${skipped:+ not measured yet:$skipped;} no measured footprint fits, so today's layout)" >&2
    echo standard
}

# ---- footprint ----------------------------------------------------------------------------------

# OT_FOOTPRINT from the shell, else .env; empty is the default, standard.
_footprint_active_name() {
    local name="${OT_FOOTPRINT:-}"
    [ -n "$name" ] || name=$(read_env_value OT_FOOTPRINT)
    echo "$name"
}

# The backend's queue gauges (unauthenticated, loopback: backend/app/api/endpoints/system/metrics.py).
_footprint_queues_url() {
    local port="${BACKEND_PORT:-}"
    [ -n "$port" ] || port=$(read_env_value BACKEND_PORT)
    echo "http://localhost:${port:-5174}/metrics/queues"
}

# 0 when no job is queued or running, 1 when one is, 2 when the API cannot answer.
footprint_jobs_state() {
    local page
    page=$(curl -fsS --max-time 10 "$(_footprint_queues_url)" 2>/dev/null) || return 2
    printf '%s\n' "$page" | grep -Eq '^celery_queue_(depth|reserved)\{' || return 2
    printf '%s\n' "$page" | awk '/^celery_queue_(depth|reserved)\{/ && $NF + 0 > 0 { busy = 1 }
        END { exit busy ? 1 : 0 }'
}

_footprint_show() {
    local name shown column
    name=$(_footprint_active_name)
    shown="${name:-$FOOTPRINT_DEFAULT}"
    footprint_value "$shown" layout >/dev/null || return 2
    if [ -n "$name" ]; then
        echo "Footprint: $shown (OT_FOOTPRINT)"
    else
        echo "Footprint: $shown (default: no OT_FOOTPRINT set)"
    fi
    for column in $(awk -F '\t' '/^#/ || NF == 0 { next } { print; exit }' "$FOOTPRINT_FILE" | tr '\t' ' '); do
        [ "$column" = footprint ] && continue
        printf '  %-24s %s\n' "$column" "$(footprint_value "$shown" "$column")"
    done
}

_footprint_switch() {
    local front="$1" restart_fn="$2" name="$3" backup
    local state=0
    footprint_value "$name" layout >/dev/null || return 2
    footprint_jobs_state || state=$?
    case $state in
        0) ;;
        1)
            echo "❌ footprint set: a job is queued or running. Nothing changed; run it again when the queues are empty." >&2
            return 1
            ;;
        *)
            echo "❌ footprint set: the API did not answer $(_footprint_queues_url), so it cannot tell whether a job is running. Nothing changed." >&2
            echo "   Fix: start the stack ($front start), wait for $front doctor to pass, then run this again." >&2
            return 1
            ;;
    esac
    [ -f .env ] || {
        echo "❌ footprint set: no .env here" >&2; return 1
    }
    backup="backups/env-before-footprint-$(date -u +%Y%m%dT%H%M%SZ)"
    (umask 077 && mkdir -p backups && cp -p .env "$backup") || {
        echo "❌ footprint set: could not back up .env to $backup. Nothing changed." >&2
        return 1
    }
    if grep -q '^OT_FOOTPRINT=' .env; then
        sed "s|^OT_FOOTPRINT=.*|OT_FOOTPRINT=$name|" .env >.env.footprint.tmp &&
            cat .env.footprint.tmp >.env && rm -f .env.footprint.tmp
    else
        printf 'OT_FOOTPRINT=%s\n' "$name" >>.env
    fi
    export OT_FOOTPRINT="$name"
    echo "✅ OT_FOOTPRINT=$name written (previous .env: $backup)"
    if [ -n "$restart_fn" ]; then
        "$restart_fn"
    else
        echo "   Apply it: $front start <dev|prod> (a restart keeps the old layout)"
    fi
}

# footprint_command <front end> <restart function or ""> [set <name>]
footprint_command() {
    local front="$1" restart_fn="$2"
    shift 2
    case "${1:-}" in
        "") _footprint_show ;;
        set)
            [ -n "${2:-}" ] || {
                echo "❌ Usage: $front footprint set <$(footprint_names | tr '\n' '|' | sed 's/|$//')>" >&2
                return 2
            }
            _footprint_switch "$front" "$restart_fn" "$2"
            ;;
        *)
            echo "❌ Usage: $front footprint [set <name>]" >&2
            return 2
            ;;
    esac
}

# The first queue a service consumes, from the `-Q` of its command in a compose file.
_compose_first_queue() {
    awk -v want="$2" '
        /^  [a-z0-9-]+:[[:space:]]*$/ { svc = $1; sub(/:.*/, "", svc) }
        svc == want && /^    command:/ && match($0, /-Q [^ ]+/) {
            split(substr($0, RSTART + 3, RLENGTH - 3), queues, ","); print queues[1]; exit
        }' "$1"
}

# The worker that runs <service>'s queues when the active footprint's layout turns <service> off
# (`logs celery-nlp-worker` on a home footprint); nothing on the standard layout. <base> is the
# first file of the caller's chain, which holds every worker's own command.
footprint_queue_owner() {
    local svc="$1" base="$2" name queue
    name=$(_footprint_active_name)
    [ -n "$name" ] || return 0
    [ "$(footprint_layout "$name" 2>/dev/null)" = home ] || return 0
    [ -f "$FOOTPRINT_HOME_OVERLAY" ] && [ -f "$base" ] || return 0
    queue=$(_compose_first_queue "$base" "$svc")
    [ -n "$queue" ] || return 0
    awk -v q="$queue" -v self="$svc" '
        /^  [a-z0-9-]+:[[:space:]]*$/ { svc = $1; sub(/:.*/, "", svc) }
        svc != self && /^    command:/ && match($0, /-Q [^ ]+/) {
            n = split(substr($0, RSTART + 3, RLENGTH - 3), queues, ",")
            for (i = 1; i <= n; i++) if (queues[i] == q) { print svc; exit }
        }' "$FOOTPRINT_HOME_OVERLAY"
}

# Print where an absorbed service's queues run and return 0; return 1 for any other service.
footprint_logs_hint() {
    local front="$1" svc="$2" base="$3" owner
    [ -n "$svc" ] || return 1
    owner=$(footprint_queue_owner "$svc" "$base")
    [ -n "$owner" ] || return 1
    echo "ℹ️  $svc does not run in the $(_footprint_active_name) footprint (home layout): its queues run in $owner."
    echo "   $front logs $owner"
}

# ---- doctor -------------------------------------------------------------------------------------

DOCTOR_FAILED=0

_doctor_ok() { echo "  ✓ $1"; }
_doctor_info() { echo "  • $1"; }
_doctor_fail() {
    echo "  ✗ $1"
    echo "      fix: $2"
    DOCTOR_FAILED=$((DOCTOR_FAILED + 1))
}

_doctor_env() {
    local value="${!1:-}"
    [ -n "$value" ] || value=$(read_env_value "$1")
    echo "${value:-$2}"
}

doctor_check_docker() {
    local have
    if ! docker info >/dev/null 2>&1; then
        _doctor_fail "Docker: the daemon does not answer" "start Docker, then run this again"
        return
    fi
    have=$(docker compose version --short 2>/dev/null)
    have="${have#v}"
    have="${have%%[-+]*}"
    if [ -n "$have" ] && [ "$(printf '%s\n%s\n' "$DOCTOR_COMPOSE_MIN" "$have" | sort -V | head -n 1)" = "$DOCTOR_COMPOSE_MIN" ]; then
        _doctor_ok "Docker Compose $have (needs $DOCTOR_COMPOSE_MIN)"
    else
        _doctor_fail "Docker Compose ${have:-not found} is older than $DOCTOR_COMPOSE_MIN" \
            "update Docker Compose: https://docs.docker.com/compose/install/"
    fi
}

doctor_check_gpu() {
    local line
    if ! command -v nvidia-smi >/dev/null 2>&1; then
        _doctor_info "GPU: no NVIDIA driver found; the stack runs on the CPU"
        return
    fi
    line=$(nvidia-smi --query-gpu=name,driver_version --format=csv,noheader 2>/dev/null | head -n 1)
    if [ -z "$line" ]; then
        _doctor_fail "GPU: nvidia-smi is installed but reads no card" "reinstall the NVIDIA driver, or install with --cpu"
    elif [ "$(docker info 2>/dev/null | grep -c 'Runtimes.*nvidia')" -gt 0 ]; then
        _doctor_ok "GPU: $line, NVIDIA container runtime present"
    else
        _doctor_fail "GPU: $line, but Docker has no nvidia runtime" \
            "install the NVIDIA Container Toolkit: https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/"
    fi
}

doctor_check_disk() {
    local free_gb
    free_gb=$(df -Pk . 2>/dev/null | awk 'NR == 2 { print int($4 / 1024 / 1024) }')
    if [ -z "$free_gb" ]; then
        _doctor_fail "Disk: free space could not be read" "check the filesystem of $(pwd)"
    elif [ "$free_gb" -lt "$DOCTOR_MIN_FREE_GB" ]; then
        _doctor_fail "Disk: ${free_gb} GB free, under ${DOCTOR_MIN_FREE_GB} GB" "free space on the disk of $(pwd)"
    else
        _doctor_ok "Disk: ${free_gb} GB free"
    fi
}

_doctor_port_bound() {
    (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null
}

# Ports matter only while the stack is down: up, it holds them itself.
doctor_check_ports() {
    local healthy="$1" pair var port busy=""
    if [ "$healthy" = yes ]; then
        _doctor_ok "Ports: held by this stack"
        return
    fi
    for pair in FRONTEND_PORT:5173 BACKEND_PORT:5174 FLOWER_PORT:5175 MINIO_CONSOLE_PORT:5179; do
        var="${pair%%:*}"
        port=$(_doctor_env "$var" "${pair#*:}")
        _doctor_port_bound "$port" && busy="$busy $var=$port"
    done
    if [ -n "$busy" ]; then
        _doctor_fail "Ports in use by another program:$busy" "stop that program, or set another port in .env"
    else
        _doctor_ok "Ports: free"
    fi
}

doctor_check_models() {
    local cache
    cache=$(_doctor_env MODEL_CACHE_DIR ./models)
    if [ -d "$cache/engine" ]; then
        _doctor_ok "Model cache: $cache/engine"
    else
        _doctor_fail "Model cache: $cache/engine is missing" "$1 download-models"
    fi
}

doctor_check_health() {
    local port
    port=$(_doctor_env BACKEND_PORT 5174)
    if curl -fsS --max-time 10 "http://localhost:$port/health/ready" >/dev/null 2>&1; then
        _doctor_ok "Services: /health/ready answers"
        return 0
    fi
    _doctor_fail "Services: http://localhost:$port/health/ready is not ready" "$1 start, then $1 logs backend"
    return 1
}

doctor_check_footprint() {
    local name min_ram min_vram ram vram
    name=$(_footprint_active_name)
    name="${name:-$FOOTPRINT_DEFAULT}"
    if ! min_ram=$(footprint_value "$name" min_ram_gb 2>&1); then
        _doctor_fail "Footprint: $min_ram" "$1 footprint set <$(footprint_names | tr '\n' ' ' | sed 's/ $//')>"
        return
    fi
    min_vram=$(footprint_value "$name" min_vram_gb)
    ram=$(host_ram_gb)
    vram=$(host_vram_gb)
    if [ "$min_ram" = unmeasured ]; then
        _doctor_info "Footprint: $name (its memory need is not measured yet; host has ${ram:-?} GB)"
    elif [ -n "$ram" ] && [ "$ram" -lt "${min_ram%%.*}" ]; then
        _doctor_fail "Footprint: $name needs ${min_ram} GB memory, the host has ${ram} GB" "$1 footprint set <a smaller footprint>"
    else
        _doctor_ok "Footprint: $name (host ${ram:-?} GB memory, ${vram} GB GPU memory)"
    fi
}

# Every path release-manifest.txt lists exists, `optional` rows included: an install keeps them all.
doctor_check_manifest() {
    local missing
    [ -f release-manifest.txt ] || {
        _doctor_fail "Manifest: release-manifest.txt is missing" "$1 update-full"
        return
    }
    missing=$(awk -F '\t' '/^[[:space:]]*#/ || NF == 0 { next } { print $1 }' release-manifest.txt |
        while IFS= read -r path; do [ -e "$path" ] || printf ' %s' "$path"; done)
    if [ -n "$missing" ]; then
        _doctor_fail "Manifest: missing$missing" "$1 update-full"
    else
        _doctor_ok "Manifest: every listed file is present"
    fi
}

doctor_run() {
    local front="$1" healthy=no
    DOCTOR_FAILED=0
    echo "OpenTranscribe doctor"
    doctor_check_docker
    doctor_check_gpu
    doctor_check_disk
    doctor_check_health "$front" && healthy=yes
    doctor_check_ports "$healthy"
    doctor_check_models "$front"
    doctor_check_footprint "$front"
    doctor_check_manifest "$front"
    if [ "$DOCTOR_FAILED" -gt 0 ]; then
        echo "$DOCTOR_FAILED check(s) failed."
        return 1
    fi
    echo "All checks passed."
}
