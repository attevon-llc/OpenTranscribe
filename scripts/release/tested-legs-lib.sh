#!/bin/bash
# Sourced by scripts/release/60-test.sh and 70-tag.sh: are the backend and engine images the gate
# ran the host-arch legs `build` recorded? One implementation for both stages, so the check made
# when the gate runs and the one made before tagging cannot drift.
#
# tested_images_are_built_legs <legs.tsv> <tested-images.tsv> <arch>
#   legs.tsv:           component, repo, platform, leg tag, image ID   (40-build.sh)
#   tested-images.tsv:  service, image ID, image reference; `#` lines skipped (stack-images.py)
# Returns 0 when the `backend` and `ot-engine` services ran exactly the `backend` and `engine`
# legs of linux/<arch>; otherwise 1, printing the reason on stdout. A side that is missing is a
# failure, never a pass.  Use:  if ! why="$(tested_images_are_built_legs ...)"; then ...
tested_images_are_built_legs() {
    local legs="$1" tested="$2" arch="$3" svc component want have tested_legs_why=""
    for svc in backend ot-engine; do
        component="$svc"
        [[ "$svc" == "ot-engine" ]] && component="engine"
        want="$(awk -F'\t' -v c="$component" -v p="linux/${arch}" '$1 == c && $3 == p { print $5 }' "$legs")"
        have="$(awk -F'\t' -v s="$svc" '!/^#/ && $1 == s { print $2 }' "$tested")"
        if [[ -z "$want" || -z "$have" ]]; then
            tested_legs_why+="${svc}: leg ${want:-missing}, tested ${have:-missing}; "
        elif [[ "$want" != "$have" ]]; then
            tested_legs_why+="${svc}: tested ${have:0:19} is not the built leg ${want:0:19}; "
        fi
    done
    [[ -z "$tested_legs_why" ]] && return 0
    printf '%s\n' "$tested_legs_why"
    return 1
}
