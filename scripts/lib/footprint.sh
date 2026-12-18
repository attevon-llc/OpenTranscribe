#!/bin/bash
# Deployment footprints: the one reader of deploy/footprints.tsv (plan 05 "Design", FP-2).
# Sourced by the CLIs and the installer, never run on its own. Docs: the footprints page.
#
#   footprint_names                      the footprints, one per line
#   footprint_value <name> <column>      one cell of the data file
#   footprint_layout <name>              home or split
#   footprint_export <name> [env_file]   export the row as the variables compose interpolates
#   footprint_overlay_args <name>        "-f deploy/compose/docker-compose.home.yml" for a home
#                                        layout, nothing for split
#   footprint_refuse <name> <file>...    return 2 with the reason when the chain's compose files
#                                        cannot run with the footprint's layout
#
# An empty name is the default footprint, standard: an install with no OT_FOOTPRINT runs
# today's layout (C11). An unknown name or column, or a missing data file, returns 2 with a
# message on stderr.
#
# A value the user set always wins over the row (C8). Compose takes a shell variable before the
# project's .env (https://docs.docker.com/compose/how-tos/environment-variables/envvars-precedence/),
# so footprint_export exports nothing the environment or the .env already names.
#
# Bash 3.2 only: the installed manager runs on macOS's /bin/bash. No associative arrays,
# mapfile, ${x,,}, namerefs or [[ -v ]] (tests/unit/tooling/test_footprints.py rejects them).

FOOTPRINT_DEFAULT=standard
FOOTPRINT_HOME_OVERLAY=deploy/compose/docker-compose.home.yml
: "${FOOTPRINT_FILE:=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/deploy/footprints.tsv}"

# Overlays refused with the home layout, one `<file name>|<reason>` per line. Each sets replicas
# on the services the home layout scales, or sets environment only on a service it turns off,
# where the setting would land on a container that never starts (inventory/footprints.md,
# "Findings outside this lane's paths"). The demo overlay is in the chain whenever .env says DEMO_MODE=true; the shell's
# DEMO_MODE is checked as well. FP-4 calls footprint_refuse before compose runs.
FOOTPRINT_HOME_REFUSED='docker-compose.gpu-scale.yml|--gpu-scale runs its own queue worker beside the workers the home layout merges
docker-compose.engine-scale.yml|--gpu-scale adds engines and workers the home layout does not lay out
docker-compose.demo.yml|DEMO_MODE=true sets replicas on the same worker services as the home layout
docker-compose.bench.yml|the bench overlay sets the worker layout itself
docker-compose.bench-gpu.yml|the bench overlay sets the worker layout itself
docker-compose.mock-llm.yml|--with-mock-llm sets environment only on celery-nlp-worker, which the home layout turns off
docker-compose.llm-test.yml|--with-llm-test sets environment only on celery-nlp-worker, which the home layout turns off
docker-compose.mock-asr.yml|--with-mock-asr sets environment only on celery-cloud-asr-worker, which the home layout turns off'

footprint_names() {
    [ -f "$FOOTPRINT_FILE" ] || {
        echo "footprint: no data file at $FOOTPRINT_FILE" >&2; return 2
    }
    awk -F '\t' '/^#/ || NF == 0 { next } !header { header = 1; next } { print $1 }' "$FOOTPRINT_FILE"
}

footprint_value() {
    local name="${1:-$FOOTPRINT_DEFAULT}" column="$2" out status
    [ -f "$FOOTPRINT_FILE" ] || {
        echo "footprint: no data file at $FOOTPRINT_FILE" >&2; return 2
    }
    out="$(awk -F '\t' -v name="$name" -v column="$column" '
    /^#/ || NF == 0 { next }
    !header { header = 1; for (i = 1; i <= NF; i++) if ($i == column) col = i; if (!col) exit 3; next }
    $1 == name { print $col; found = 1; exit }
    END { if (col && !found) exit 4 }
  ' "$FOOTPRINT_FILE")"
    status=$?
    case "$status" in
        0) printf '%s\n' "$out" ;;
        3)
            echo "footprint: $FOOTPRINT_FILE has no column '$column'" >&2; return 2
            ;;
        4)
            echo "footprint: unknown footprint '$name' (known: $(footprint_names | tr '\n' ' '))" >&2
            return 2
            ;;
        *)
            echo "footprint: cannot read $FOOTPRINT_FILE" >&2; return 2
            ;;
    esac
}

footprint_layout() {
    footprint_value "$1" layout
}

# True when the user set <var>: in the shell (exported or not) or as a key of <env_file>.
_footprint_user_set() {
    local var="$1" env_file="$2" set_here
    case "$var" in *[!A-Za-z0-9_]* | "") return 1 ;; esac
    eval "set_here=\${$var+x}"
    [ -n "$set_here" ] && return 0
    [ -f "$env_file" ] && grep -Eq "^[[:space:]]*(export[[:space:]]+)?${var}[[:space:]]*=" "$env_file"
}

# Export <var>=<value> unless the user set <var>; `-` in the data file means "do not export".
_footprint_set() {
    local var="$1" value="$2" env_file="$3"
    [ "$value" = "-" ] && return 0
    _footprint_user_set "$var" "$env_file" && return 0
    export "$var=$value"
}

footprint_export() {
    local name="${1:-$FOOTPRINT_DEFAULT}" env_file="${2:-.env}" layout heap pair column
    layout="$(footprint_layout "$name")" || return 2
    _footprint_set OT_FOOTPRINT "$name" "$env_file"
    if [ "$layout" = home ]; then
        for pair in cpu_worker_concurrency:OT_HOME_CPU_CONCURRENCY \
            io_worker_concurrency:OT_HOME_IO_CONCURRENCY \
            flower:OT_HOME_FLOWER_REPLICAS docs:OT_HOME_DOCS_REPLICAS; do
            column="${pair%%:*}"
            _footprint_set "${pair#*:}" "$(footprint_value "$name" "$column")" "$env_file" || return 2
        done
    fi
    heap="$(footprint_value "$name" search_heap)" || return 2
    [ "$heap" = "-" ] || _footprint_set OPENSEARCH_JAVA_OPTS "-Xms$heap -Xmx$heap" "$env_file"
    _footprint_set OT_ENGINE_GPU_PROFILE "$(footprint_value "$name" engine_gpu_profile)" "$env_file"
    _footprint_set OT_ENGINE_CPU_PROFILE "$(footprint_value "$name" engine_cpu_profile)" "$env_file"
}

footprint_overlay_args() {
    local layout
    layout="$(footprint_layout "$1")" || return 2
    if [ "$layout" = home ]; then
        printf '%s\n' "-f $FOOTPRINT_HOME_OVERLAY"
    fi
}

footprint_refuse() {
    local name="${1:-$FOOTPRINT_DEFAULT}" layout file entry
    layout="$(footprint_layout "$name")" || return 2
    [ $# -gt 0 ] && shift
    [ "$layout" = home ] || return 0
    if [ "${DEMO_MODE:-}" = true ]; then
        echo "footprint $name: refused with DEMO_MODE=true: the demo overlay sets replicas on the same worker services as the home layout" >&2
        return 2
    fi
    for file in "$@"; do
        while IFS= read -r entry; do
            if [ "${file##*/}" = "${entry%%|*}" ]; then
                echo "footprint $name: refused with ${entry%%|*}: ${entry#*|}" >&2
                return 2
            fi
        done <<EOF
$FOOTPRINT_HOME_REFUSED
EOF
    done
}
