#!/bin/bash
# The NVIDIA streaming models for live sessions are opted in automatically (owner ruling):
# download-models.sh and the offline installer accept their licences with the token the engine
# prints (`--accept-licence`, so the engine still checks it and records the acceptance) instead of
# asking the operator to type `accept`. Opt out with OT_ENGINE_STREAMING_MODELS=false (environment
# or .env) or `download-models.sh --no-streaming-models`. Sourced; no side effects.

# <set>:<licence id> the automatic acceptance covers. A set whose manifest entry names another
# licence id is asked about like any other licensed set.
OT_STREAMING_OPTIN_SETS="nemotron-speech-streaming-en-0_6b:nvidia-open-model-license nemotron-3_5-asr-streaming-0_6b:openmdw-1.1"

# ot_is_streaming_set NAME
ot_is_streaming_set() { [[ " $OT_STREAMING_OPTIN_SETS" == *" $1:"* ]]; }

# ot_streaming_covered NAME TOKEN: the automatic acceptance covers this licence of this set.
ot_streaming_covered() { [[ " $OT_STREAMING_OPTIN_SETS " == *" $1:${2%@*} "* ]]; }

# ot_streaming_missing_sets ENGINE_DIR MANIFEST: the streaming sets that have no converted weights
# under ENGINE_DIR at the revision the model manifest pins (<set>/<revision>/model.safetensors, the
# layout `models pull` and `convert` write). A set with no readable pin counts as missing.
ot_streaming_missing_sets() {
    local entry name revision
    for entry in $OT_STREAMING_OPTIN_SETS; do
        name=${entry%%:*}
        revision=$(awk -v header="[sets.$name]" '
            /^\[/ { in_set = ($0 == header) }
            in_set && $1 == "revision" { gsub(/"/, "", $3); print $3 }
        ' "$2")
        [[ -n $revision && -s $1/$name/$revision/model.safetensors ]] || printf '%s\n' "$name"
    done
}

# ot_streaming_off_reason CHOICE DEPLOYMENT_MODE FORCE_CPU_MODE DETECTED_DEVICE: why nothing is
# opted in on this deployment, empty when the opt-in applies. Any choice but `true` or empty opts
# out: consent is not guessed. The CPU engine has no streaming backend.
ot_streaming_off_reason() {
    case "$1" in
        '' | true) ;;
        *)
            echo "OT_ENGINE_STREAMING_MODELS=$1"
            return 0
            ;;
    esac
    if [[ $2 == lite || $3 == true || $4 == cpu || $4 == mps ]]; then
        echo "the CPU engine cannot run them"
    fi
}

# ot_streaming_describe MANIFEST: each set's licence, link, download and disk size, and the totals,
# read from the engine's model manifest (the only place sizes are written). Disk is the downloaded
# files plus the converted ones. Returns 1 when there is no manifest to read.
ot_streaming_describe() {
    local manifest="$1" entry names=()
    [[ -f "$manifest" ]] || return 1
    for entry in $OT_STREAMING_OPTIN_SETS; do names+=("${entry%%:*}"); done
    awk -v wanted="${names[*]}" '
        BEGIN { n = split(wanted, order, " ") }
        /^\[/ {
            kind = ""; set = ""
            for (i = 1; i <= n; i++) {
                if ($0 == "[[sets." order[i] ".files]]") { kind = "files"; set = order[i] }
                if ($0 == "[[sets." order[i] ".converted]]") { kind = "converted"; set = order[i] }
                if ($0 == "[sets." order[i] ".acceptance]") { kind = "licence"; set = order[i] }
            }
            next
        }
        kind == "files" && $1 == "size" { download[set] += $3; disk[set] += $3 }
        kind == "converted" && $1 == "size" { disk[set] += $3 }
        kind == "licence" && ($1 == "licence_id" || $1 == "url") {
            value = $3; gsub(/"/, "", value)
            if ($1 == "url") url[set] = value; else licence[set] = value
        }
        END {
            for (i = 1; i <= n; i++) {
                s = order[i]
                if (!download[s]) exit 1
                printf "  %s: licence %s (%s); %.1f GB download, %.1f GB disk\n", \
                    s, licence[s], url[s], download[s] / 1e9, disk[s] / 1e9
                all_download += download[s]; all_disk += disk[s]
            }
            printf "  Together: %.1f GB download, %.1f GB disk, on top of the other models.\n", \
                all_download / 1e9, all_disk / 1e9
        }
    ' "$manifest"
}
