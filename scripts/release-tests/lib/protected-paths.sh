#!/bin/bash
# The protected-path test. Needs GR_PROTECTED_PATHS, gr_realpath and gr_path_inside (guardrails.sh).

# gr_inside_protected RESOLVED
#   Prints the protected path RESOLVED lies under and returns 0; returns 1 when it is not protected.
#   The runs folder is the one sanctioned exception: it sits inside the main checkout (a protected
#   path) on purpose, so models/ and the runs share a filesystem, but only STRICTLY inside it and
#   only when it is a proper subfolder, never the protected path itself or a parent of it.
gr_inside_protected() {
    local resolved="$1" protected runs
    runs="$(gr_realpath "$OT_TEST_RUNS_DIR")"
    for protected in "${GR_PROTECTED_PATHS[@]}"; do
        gr_path_inside "$resolved" "$protected" || continue
        if [[ "$runs" != "$(gr_realpath "$protected")" ]] && gr_path_inside "$runs" "$protected" &&
            gr_path_inside "$resolved" "$runs"; then
            continue
        fi
        printf '%s' "$protected"
        return 0
    done
    return 1
}
