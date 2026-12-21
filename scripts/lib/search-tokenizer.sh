#!/bin/bash
# The search embedder's tokenizer.json, checked where an air-gapped install gets its models. The
# backend truncates search text with the tokenizer.json of the engine set the engine embeds with
# (backend/app/services/embeddings/engine_tokenizer.py) and has no other source offline: without it
# every file is transcribed and none is ever found by search. Sourced by the offline package builder
# and installer; no side effects.

# The engine sets whose tokenizer.json the backend reads: ENGINE_TOKENIZER_SETS in
# engine_tokenizer.py (backend/tests/unit/embeddings/test_engine_tokenizer.py keeps the two equal).
OT_SEARCH_TOKENIZER_SETS="embed-minilm-l6"

# ot_marker_field MARKER SET FIELD: the string value of FIELD inside SET's block of the engine's
# provisioning record (`ot-engine models verify` writes it pretty-printed, one key per line).
ot_marker_field() {
    awk -v set="\"$2\":" -v field="\"$3\":" '
        !inside && $1 == set && $2 == "{" { inside = 1; depth = 0 }
        inside {
            depth += gsub(/{/, "{") - gsub(/}/, "}")
            if ($1 == field) { value = $2; gsub(/[",]/, "", value); print value; exit }
            if (depth <= 0) exit
        }
    ' "$1"
}

# ot_search_tokenizer_problems ENGINE_DIR: one line per search tokenizer the engine models
# directory does not hold as verified (recorded in engine-provision.json, present at
# <set>/<revision>/tokenizer.json, sha256 equal to the record). Empty output means all is well.
ot_search_tokenizer_problems() {
    local dir="$1" marker="$1/engine-provision.json" set revision expected file actual
    if [ ! -s "$marker" ]; then
        echo "no engine-provision.json in $dir (the engine's models were never verified)"
        return 0
    fi
    for set in $OT_SEARCH_TOKENIZER_SETS; do
        revision="$(ot_marker_field "$marker" "$set" revision)"
        expected="$(ot_marker_field "$marker" "$set" tokenizer.json)"
        if [ -z "$revision" ] || [ -z "$expected" ]; then
            echo "engine set $set (search embeddings) is not verified in $marker"
            continue
        fi
        file="$dir/$set/$revision/tokenizer.json"
        if [ ! -s "$file" ]; then
            echo "$file is missing (engine set $set, search embeddings)"
            continue
        fi
        actual="$(sha256sum "$file" | awk '{print $1}')"
        [ "$actual" = "$expected" ] ||
            echo "$file has sha256 $actual, the engine verified $expected"
    done
    return 0
}
