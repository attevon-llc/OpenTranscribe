#!/bin/bash
# `./opentr.sh bench parity`: export -> score -> gate for a FINISHED benchmark run, and
# `bench compare` (moved here from opentr.sh, whose size is ratcheted). Sourced by opentr.sh;
# `bench_parity` is the whole parity arm. It starts no stack, builds nothing and touches no GPU:
# it reads the run's uploaded transcripts out of the run's database container
# (scripts/bench/export_hypotheses.py), scores them on the CPU, and compares the scores with the
# committed baseline under docs/results/benchmark-corpus/parity_thresholds.json.
#
#   ./opentr.sh bench parity --set ami_test16 --family diar --system v080-w1 \
#       --run benchmark/results/v080/<run> --db-container otfresh-<name>-postgres-1 \
#       [--engine-metrics --engine-url http://127.0.0.1:PORT/metrics [--engine-container NAME]
#        [--engine-before FILE]]
#
# Exit: 0 every gate passed, 1 a gate failed, 2 bad input or a failed step.

BENCH_PARITY_SETS="ami_test16 icsi_s8 ladder"
BENCH_PARITY_FAMILIES="diar whisper parakeet light"

bench_parity_usage() {
    cat <<'USAGE'
Usage: ./opentr.sh bench parity --set <ami_test16|icsi_s8|ladder> --family <diar|whisper|parakeet|light>
                                --system <label> --run <dir> --db-container <name>
                                [--refs <dir>] [--thresholds <file>] [--rttm-root <dir>]
                                [--engine-metrics --engine-url <url> --engine-gpu <N|cpu>
                                 [--engine-container <name>] [--engine-before <file>]
                                 [--engine-peaks <file>]]

  Runs export -> score -> gate for a finished run, and prints the gate's table. Starts no stack.
  --run             the benchmark run directory (its metrics.json lists the uploaded files)
  --db-container    the run's Postgres container, e.g. otfresh-<name>-postgres-1
  --refs            ot-parity-ref/v1 directory (default: benchmark/parity_refs/<ami|icsi>)
  --engine-metrics  also scrape the engine's /metrics and gate the eff.* keys (needs --engine-url
                    and --engine-gpu: the card index the run used, or "cpu"; eff.json records its
                    name, PCI bus id and the commit);
                    --engine-container runs the scrape inside that container (python3 required),
                    --engine-before is a scrape taken before the run (default: counters began at 0),
                    --engine-peaks the file `engine_metrics_snapshot.py watch` wrote during it
  OT_EVAL_PYTHON    interpreter with the backend requirements (default backend/venv/bin/python)
USAGE
}

bench_parity_fail() {
    echo "❌ $*" >&2
    return 2
}

# The reference directory a set is scored against: AMI and ICSI have word references; the ladder
# is speed only (no references), so it cannot be gated for accuracy.
bench_parity_default_refs() {
    case "$1" in
        ami_test16) echo "benchmark/parity_refs/ami" ;;
        icsi_s8) echo "benchmark/parity_refs/icsi" ;;
        *) echo "" ;;
    esac
}

bench_parity() {
    local set="" family="" system="" run="" db="" refs="" rttm_root=""
    local thresholds="docs/results/benchmark-corpus/parity_thresholds.json"
    local with_eff=0 eff_url="" eff_container="" eff_before="" eff_gpu="" eff_peaks=""
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --engine-metrics)
                with_eff=1; shift
                ;;
            -h | --help)
                bench_parity_usage; return 0
                ;;
            --set | --family | --system | --run | --db-container | --refs | --thresholds | --rttm-root | \
                --engine-url | --engine-container | --engine-before | --engine-gpu | --engine-peaks)
                [[ $# -ge 2 ]] || {
                    bench_parity_fail "$1 requires a value."; return 2
                }
                case "$1" in
                    --set) set="$2" ;;
                    --family) family="$2" ;;
                    --system) system="$2" ;;
                    --run) run="$2" ;;
                    --db-container) db="$2" ;;
                    --refs) refs="$2" ;;
                    --thresholds) thresholds="$2" ;;
                    --rttm-root) rttm_root="$2" ;;
                    --engine-url) eff_url="$2" ;;
                    --engine-container) eff_container="$2" ;;
                    --engine-before) eff_before="$2" ;;
                    --engine-gpu) eff_gpu="$2" ;;
                    --engine-peaks) eff_peaks="$2" ;;
                esac
                shift 2
                ;;
            *)
                bench_parity_fail "Unknown argument: $1"
                bench_parity_usage >&2; return 2
                ;;
        esac
    done

    [[ " $BENCH_PARITY_SETS " == *" $set "* ]] ||
        {
            bench_parity_fail "--set must be one of: $BENCH_PARITY_SETS"; return 2
        }
    [[ " $BENCH_PARITY_FAMILIES " == *" $family "* ]] ||
        {
            bench_parity_fail "--family must be one of: $BENCH_PARITY_FAMILIES"; return 2
        }
    [[ -n "$system" && -n "$run" && -n "$db" ]] ||
        {
            bench_parity_fail "--system, --run and --db-container are required."; return 2
        }
    [[ -f "$run/metrics.json" ]] ||
        {
            bench_parity_fail "$run/metrics.json not found: --run is a finished benchmark run."; return 2
        }
    if [[ "$with_eff" -eq 1 && -z "$eff_url" ]]; then
        bench_parity_fail "--engine-metrics needs --engine-url (the engine's /metrics address)."
        return 2
    fi

    if [[ "$with_eff" -eq 1 && ! "$eff_gpu" =~ ^([0-9]+|cpu)$ ]]; then
        bench_parity_fail "--engine-metrics needs --engine-gpu <N|cpu>: every number records its card."
        return 2
    fi

    local corpus_map="docs/results/benchmark-corpus/parity_${set}.json"
    [[ -f "$corpus_map" ]] || {
        bench_parity_fail "$corpus_map not found."; return 2
    }
    [[ -n "$refs" ]] || refs="$(bench_parity_default_refs "$set")"
    [[ -n "$refs" ]] ||
        {
            bench_parity_fail "The '$set' set has no references (speed only); pass --refs."; return 2
        }
    [[ -d "$refs" ]] ||
        {
            bench_parity_fail "References not found at $refs (scripts/bench/parity/build_word_refs.py writes them)."; return 2
        }

    local py="${OT_EVAL_PYTHON:-backend/venv/bin/python}"
    [[ -x "$py" ]] || {
        bench_parity_fail "No usable interpreter at '$py'. Set OT_EVAL_PYTHON."; return 2
    }

    local out="$run/parity/$system"
    mkdir -p "$out/hyp" || return 2
    local scorer="scripts/bench/score_asr_parity.py" score_args=()
    if [[ "$family" == "diar" ]]; then
        scorer="scripts/bench/score_diar_parity.py"
        [[ -z "$rttm_root" ]] || score_args+=(--rttm-root "$rttm_root")
    fi

    local rc=0
    echo "== 1/3 export hypotheses ($set, $system)"
    "$py" scripts/bench/export_hypotheses.py --db-container "$db" --run-metrics "$run/metrics.json" \
        --map "$corpus_map" --system "$system" --out "$out/hyp" || return 2
    echo "== 2/3 score ($family)"
    "$py" "$scorer" --hyp "$out/hyp" --ref "$refs" --out "$out/scores.json" ${score_args[@]+"${score_args[@]}"} || return 2
    echo "== 3/3 gate ($family)"
    "$py" scripts/bench/parity_gate.py --scores "$out/scores.json" --thresholds "$thresholds" \
        --family "$family" --report "$out/gate_${family}.md"
    rc=$?
    [[ $rc -eq 0 ]] && echo "gate ($family): pass" || echo "gate ($family): exit $rc"
    cat "$out/gate_${family}.md" 2>/dev/null

    if [[ "$with_eff" -eq 1 ]]; then
        local eff_rc
        bench_parity_efficiency "$py" "$out" "$system" "$thresholds" "$eff_url" "$eff_container" "$eff_before" "$eff_gpu" "$eff_peaks"
        eff_rc=$?
        [[ $eff_rc -le $rc ]] || rc=$eff_rc
    fi
    return $rc
}

# Scrape the engine's /metrics after the run, turn the counters into eff.* values and gate them.
# The eff.* family has no rules until the measurement session records its bounds; until then the
# values are written and printed, and the gate step says so instead of failing as "no thresholds".
bench_parity_efficiency() {
    local py="$1" out="$2" system="$3" thresholds="$4" url="$5" container="$6" before="$7"
    local gpu="$8" peaks="$9" after="$out/engine_after.prom" score_args=()
    if [[ "$gpu" == "cpu" ]]; then score_args+=(--cpu-only); else score_args+=(--gpu "$gpu"); fi
    [[ -z "$peaks" ]] || score_args+=(--vram-peaks "$peaks")
    echo "== engine metrics ($url)"
    if [[ -n "$container" ]]; then
        docker exec -i "$container" python3 - scrape --url "$url" <scripts/bench/engine_metrics_snapshot.py \
            >"$after" || {
                bench_parity_fail "scrape inside $container failed (python3 needed there)."; return 2
            }
    else
        "$py" scripts/bench/engine_metrics_snapshot.py scrape --url "$url" --out "$after" || return 2
    fi
    [[ -z "$before" ]] || score_args+=(--before "$before")
    "$py" scripts/bench/engine_metrics_snapshot.py score --after "$after" "${score_args[@]}" \
        --system "$system" --out "$out/eff.json" || return 2
    if "$py" - "$thresholds" <<'PY'
import json, sys
rules = json.load(open(sys.argv[1]))["metrics"].values()
sys.exit(0 if any(r.get("family") == "eff" for r in rules) else 1)
PY
    then
        "$py" scripts/bench/parity_gate.py --scores "$out/eff.json" --thresholds "$thresholds" \
            --family eff --report "$out/gate_eff.md"
        local rc=$?
        cat "$out/gate_eff.md" 2>/dev/null
        return $rc
    fi
    echo "eff.* has no bounds in $thresholds yet: values recorded in $out/eff.json, not gated."
    return 0
}

# `./opentr.sh bench compare <master.csv> <branch.csv>`: side-by-side upload-speed table.
bench_compare() {
    local master_csv="$1" branch_csv="$2"
    if [[ -z "$master_csv" || -z "$branch_csv" ]]; then
        echo "❌ Usage: ./opentr.sh bench compare <master.csv> <branch.csv>"
        return 1
    fi
    if [[ ! -f "scripts/bench/compare_baseline.py" ]]; then
        echo "❌ scripts/bench/compare_baseline.py not found — switch to the branch first."
        return 1
    fi
    # shellcheck disable=SC1091 # the venv's activate script is generated at install time and is not in the checkout
    source backend/venv/bin/activate
    python3 scripts/bench/compare_baseline.py "$master_csv" "$branch_csv"
}
