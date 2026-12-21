#!/bin/bash
# The engine pod's link-models init container. Init containers run to completion, in order, before
# the engine starts, and a failed one is restarted until it succeeds
# (https://kubernetes.io/docs/concepts/workloads/pods/init-containers/).
#
# It does for the chart what a --fresh compose stack does on the host: every set of the read-only
# claim mounted at /models/engine-shared (engine.models.sharedExistingClaim) becomes a symlink in
# the writable /models/engine the engine serves from, the provisioning marker is copied and the
# licence record appended. No weight is copied, and nothing that exists in /models/engine is replaced,
# so a second run (a restarted pod) changes nothing. tune/ and cuda-cache/ stay the engine's own.
#
# engine_link_shared_models below is scripts/lib/engine-overlay.sh's, verbatim, run by the same bash
# (the engine image is Debian); deploy/helm/tests/check_parity.py fails when the two differ.
#
# Usage: link-shared-models.sh [DEST [SHARED]]   (defaults: the pod's /models/engine and /models/engine-shared)
# Env:   OT_LINK_REQUIRED_SETS  set directories (space-separated) the engine's configuration needs
# Exit:  0 linked, 1 the shared claim is missing, a required set is missing, or no set is verified.
set -euo pipefail

engine_link_shared_models() {
    local dir="$1" shared="$2" entry name child cname
    [ -d "$shared" ] || return 0
    for entry in "$shared"/*; do
        [ -e "$entry" ] || continue
        name="$(basename "$entry")"
        case "$name" in tune | cuda-cache | licences | engine-provision.json) continue ;; esac
        if [ ! -e "$dir/$name" ] && [ ! -L "$dir/$name" ]; then
            ln -s "/models/engine-shared/$name" "$dir/$name"
        elif [ -d "$entry" ] && [ -d "$dir/$name" ] && [ ! -L "$dir/$name" ]; then
            for child in "$entry"/*; do
                [ -e "$child" ] || continue
                cname="$(basename "$child")"
                [ -e "$dir/$name/$cname" ] || [ -L "$dir/$name/$cname" ] ||
                    ln -s "/models/engine-shared/$name/$cname" "$dir/$name/$cname"
            done
        fi
    done
    if [ -f "$shared/engine-provision.json" ] &&
        { [ ! -e "$dir/engine-provision.json" ] || [ "$shared/engine-provision.json" -nt "$dir/engine-provision.json" ]; }; then
        cp "$shared/engine-provision.json" "$dir/engine-provision.json"
    fi
    local log="licences/acceptances.jsonl" line
    if [ -f "$shared/$log" ]; then
        mkdir -p "$dir/licences"
        touch "$dir/$log"
        # A final line without a newline must not fuse with the next appended one.
        [ ! -s "$dir/$log" ] || [ -z "$(tail -c1 "$dir/$log")" ] || echo >>"$dir/$log"
        while IFS= read -r line || [ -n "$line" ]; do
            [ -n "$line" ] || continue
            grep -qxF -- "$line" "$dir/$log" || printf '%s\n' "$line" >>"$dir/$log"
        done <"$shared/$log"
    fi
}

dest="${1:-/models/engine}"
shared="${2:-/models/engine-shared}"
fix="provision the cache with ./scripts/ops/download-models.sh, or run ot-engine models pull --set <set> then models verify --set <set> against it"
if [ ! -d "$shared" ]; then
    echo "link-models: $shared is not mounted (engine.models.sharedExistingClaim)" >&2
    exit 1
fi
engine_link_shared_models "$dest" "$shared"
missing=""
for want in ${OT_LINK_REQUIRED_SETS:-}; do
    [ -e "$dest/$want" ] || [ -e "$shared/$want" ] || missing="$missing $want"
done
if [ -n "$missing" ]; then
    echo "link-models: the model cache in engine.models.sharedExistingClaim has no set:$missing." >&2
    echo "link-models: the engine needs them (engine.models.requiredSets): $fix." >&2
    exit 1
fi
if ! grep -q '"revision"' "$dest/engine-provision.json" 2>/dev/null; then
    echo "link-models: no verified set: $shared/engine-provision.json is missing or names none; $fix." >&2
    exit 1
fi
echo "link-models: linked $shared into $dest"
