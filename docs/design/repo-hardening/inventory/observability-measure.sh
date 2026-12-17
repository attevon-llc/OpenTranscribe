#!/usr/bin/env bash
# Idle memory of each trace-store candidate (OBS-1, plan 09). Starts each candidate alone with
# `docker run`, waits, reads its memory once, removes it. Run once by the coordinator; it needs
# no OpenTranscribe stack and touches none: no published port, no network, no named volume, and
# it removes only the containers it started (by the exact name it gave them).
#
#   observability-measure.sh [--idle-seconds N] [--only NAME[,NAME]] [--out FILE]
#
# Output: one TSV row per candidate: name, image, state, memory in MiB, limit, restarts.
# The 300 MB rule of plan 09 is applied by the reader, not here.
#
# Docs: https://docs.docker.com/reference/cli/docker/container/stats/
#       https://www.jaegertracing.io/docs/2.23/getting-started/
#       https://docs.victoriametrics.com/victoriatraces/
#       https://grafana.com/docs/tempo/latest/configuration/
#       https://github.com/open-telemetry/opentelemetry-collector-contrib/blob/v0.167.0/exporter/fileexporter/README.md
set -euo pipefail

readonly PREFIX="ot-obs1-measure"
readonly MEMORY_CAP="1g"

# name|image (tag and digest as published on 2026-12-17)
readonly CANDIDATES=(
    "jaeger|jaegertracing/jaeger:2.23.0@sha256:3823829974ccfc2485d2e48b165579091f32295022ae80ca49704e2f4834116e"
    "victoriatraces|victoriametrics/victoria-traces:v0.13.0@sha256:3018df8f99429d7d3029167ab9f70848bf0a778c31c49dff16c86c7e34759fbd"
    "tempo|grafana/tempo:2.10.11@sha256:e9b87299373f864bcab2ec24e7c65a02569128587f7db375fd2f6d7a0cd2a745"
    "collector-file|otel/opentelemetry-collector:0.167.0@sha256:5aa3a4501ec3748a48ec7bc1558ce8803d8250f3f859cd8fbc789f3f771dac83"
)

idle_seconds=120
only=""
out=""
work=""
current=""

usage() {
    sed -n '2,11p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

cleanup() {
    if [[ -n "$current" ]]; then
        docker rm -f "$current" >/dev/null 2>&1 || true
    fi
    if [[ -n "$work" ]]; then
        rm -rf "$work"
    fi
}

write_configs() {
    cat >"$work/tempo.yaml" <<'YAML'
server:
  http_listen_port: 3200
distributor:
  receivers:
    otlp:
      protocols:
        http:
          endpoint: 0.0.0.0:4318
storage:
  trace:
    backend: local
    local:
      path: /var/tempo/blocks
    wal:
      path: /var/tempo/wal
YAML
    cat >"$work/collector.yaml" <<'YAML'
receivers:
  otlp:
    protocols:
      http:
        endpoint: 0.0.0.0:4318
processors:
  batch: {}
exporters:
  file:
    path: /data/traces.json
    rotation:
      max_megabytes: 50
      max_backups: 4
service:
  pipelines:
    traces:
      receivers: [otlp]
      processors: [batch]
      exporters: [file]
YAML
    chmod 0644 "$work/tempo.yaml" "$work/collector.yaml"
}

# Prints the extra `docker run` arguments of one candidate, one per line: options, then "--",
# then the command.
candidate_args() {
    case "$1" in
        jaeger) printf '%s\n' "--" ;;
        victoriatraces)
            printf '%s\n' "--tmpfs" "/vtraces:rw,mode=1777" "--" "-storageDataPath=/vtraces"
            ;;
        tempo)
            printf '%s\n' "--tmpfs" "/var/tempo:rw,mode=1777" \
                "-v" "$work/tempo.yaml:/etc/tempo.yaml:ro" "--" "-config.file=/etc/tempo.yaml"
            ;;
        collector-file)
            printf '%s\n' "--tmpfs" "/data:rw,mode=1777" \
                "-v" "$work/collector.yaml:/etc/otelcol/config.yaml:ro" "--" \
                "--config=/etc/otelcol/config.yaml"
            ;;
        *)
            echo "unknown candidate: $1" >&2; return 2
            ;;
    esac
}

measure() {
    local name="$1" image="$2" line state restarts usage
    local -a options=() command=()
    local seen_separator=0
    while IFS= read -r line; do
        if [[ "$seen_separator" -eq 0 ]] && [[ "$line" = "--" ]]; then
            seen_separator=1
        elif [[ "$seen_separator" -eq 0 ]]; then
            options+=("$line")
        else
            command+=("$line")
        fi
    done < <(candidate_args "$name")

    docker pull --quiet "$image" >/dev/null || return 1

    docker run -d --name "$current" --network none --memory "$MEMORY_CAP" \
        --label "ot.obs1.measure=1" "${options[@]}" "$image" "${command[@]}" >/dev/null || return 1
    sleep "$idle_seconds"

    state="$(docker inspect --format '{{.State.Status}}' "$current")"
    restarts="$(docker inspect --format '{{.RestartCount}}' "$current")"
    if [[ "$state" = "running" ]]; then
        usage="$(docker stats --no-stream --format '{{.MemUsage}}' "$current")"
    else
        usage="not-measured / $MEMORY_CAP"
        docker logs --tail 20 "$current" >&2 || true
    fi
    printf '%s\t%s\t%s\t%s\t%s\t%s\n' \
        "$name" "$image" "$state" "${usage%% / *}" "${usage##* / }" "$restarts"
    docker rm -f "$current" >/dev/null || return 1
}

main() {
    while [[ "$#" -gt 0 ]]; do
        case "$1" in
            --idle-seconds)
                idle_seconds="$2"; shift 2
                ;;
            --only)
                only="$2"; shift 2
                ;;
            --out)
                out="$2"; shift 2
                ;;
            -h | --help)
                usage; exit 0
                ;;
            *)
                echo "unknown argument: $1" >&2
                usage >&2; exit 2
                ;;
        esac
    done
    case "$idle_seconds" in
        '' | *[!0-9]*)
            echo "--idle-seconds takes a whole number" >&2; exit 2
            ;;
    esac
    command -v docker >/dev/null || {
        echo "docker is not on PATH" >&2; exit 2
    }

    trap cleanup EXIT
    work="$(mktemp -d)"
    chmod 0755 "$work"
    write_configs

    local entry name image failed=0 rows
    rows="$(printf 'name\timage\tstate\tmemory\tlimit\trestarts\n')"
    for entry in "${CANDIDATES[@]}"; do
        name="${entry%%|*}"
        image="${entry#*|}"
        if [[ -n "$only" ]] && [[ ",$only," != *",$name,"* ]]; then
            continue
        fi
        if docker inspect "$PREFIX-$name" >/dev/null 2>&1; then
            echo "container $PREFIX-$name already exists: another run is in flight" >&2
            exit 3
        fi
        current="$PREFIX-$name"
        rows+=$'\n'"$(measure "$name" "$image")" || failed=1
        current=""
    done
    if [[ -n "$out" ]]; then
        printf '%s\n' "$rows" >"$out"
    fi
    printf '%s\n' "$rows"
    # A candidate that did not stay up is a failed measurement, never a zero.
    if [[ "$failed" -ne 0 ]] || [[ "$rows" == *not-measured* ]]; then
        exit 1
    fi
}

main "$@"
