#!/bin/bash
#
# scripts/lib/compose-labels.sh — keep a throwaway container from claiming a compose project.
# Sourced; installs no trap. Python twin: scripts/lib/compose_labels.py.
#
# WHY: `docker compose build` stamps com.docker.compose.project/service/version on the image, and
# every container started from it inherits them. The stack checks (stack_core.verify_isolation,
# compose-project.sh) and the test-artifact sweep read those labels, so a test container running a
# locally built stack image with a plain `docker run` counted as the stack's `backend` service.
# Docker cannot delete an inherited label; `--label key=` replaces its value with an empty one,
# and an empty project is "not a compose container" to every reader. The full story is
# scripts/lib/gate-container.sh (gc_build).
#
#   cl_compose_labels IMAGE            the com.docker.compose.* keys IMAGE carries with a value
#   cl_blank_label_args ARRAY IMAGE    sets the caller's array to (--label key= ...) for IMAGE

# cl_compose_labels IMAGE -> the com.docker.compose.* label keys IMAGE carries with a value.
cl_compose_labels() {
    local out key val
    out="$(docker image inspect --format \
        '{{range $k, $v := .Config.Labels}}{{printf "%s\t%s\n" $k $v}}{{end}}' "$1")" || return 1
    while IFS=$'\t' read -r key val; do
        [[ "$key" == com.docker.compose.* && -n "$val" ]] && printf '%s\n' "$key"
    done <<<"$out"
    return 0
}

# cl_blank_label_args ARRAY IMAGE -> ARRAY=(--label key= ...) for every compose label IMAGE carries.
# Fails (leaving ARRAY empty) when IMAGE cannot be inspected: a caller must not run an image it
# could not check, since the run would then claim the stack's project.
cl_blank_label_args() {
    local -n _cl_out="$1"
    local keys key
    _cl_out=()
    keys="$(cl_compose_labels "$2")" || return 1
    while IFS= read -r key; do
        [[ -n "$key" ]] && _cl_out+=(--label "$key=")
    done <<<"$keys"
    return 0
}
