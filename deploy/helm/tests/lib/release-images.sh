# shellcheck shell=bash
# The images Scenario H loads into its k3d clusters: the release's own host-arch legs
# (.release/<version>/legs.tsv, written by the build stage), named the way the chart renders them
# (docker.io/davidamacey/opentranscribe-<component>:<VERSION>, image.tag empty = appVersion). A name
# is an alias (`docker tag`) of the built leg, so the cluster runs the image the release tested.

# hr_chart_images LEGS_TSV VERSION ALIAS_LOG: print one chart reference per component; aliases this
# call created (none existed before) go to ALIAS_LOG, for hr_remove_aliases. Returns 3 when a leg is
# missing or not local: the scenario then did not run, it did not fail.
hr_chart_images() {
    local legs="$1" version="$2" alias_log="$3" component leg ref arch
    arch="linux/$(docker version --format '{{.Server.Arch}}' 2>/dev/null || echo amd64)"
    [[ -s "$legs" ]] || {
        echo "Scenario H: no $legs (run the build stage first)" >&2
        return 3
    }
    for component in backend engine frontend; do
        leg="$(awk -F'\t' -v c="$component" -v p="$arch" '$1 == c && $3 == p { print $4 }' "$legs" | tail -n 1)"
        ref="docker.io/davidamacey/opentranscribe-${component}:${version}"
        if [[ -z "$leg" ]] || ! docker image inspect "$leg" >/dev/null 2>&1; then
            echo "Scenario H: no local $component leg for $arch in $legs" >&2
            return 3
        fi
        if ! docker image inspect "$ref" >/dev/null 2>&1; then
            docker tag "$leg" "$ref" || return 3
            printf '%s\n' "$ref" >>"$alias_log"
        elif [[ "$(docker image inspect --format '{{.Id}}' "$ref")" != "$(docker image inspect --format '{{.Id}}' "$leg")" ]]; then
            echo "Scenario H: $ref exists and is not the built $component leg $leg" >&2
            return 3
        fi
        printf '%s\n' "$ref"
    done
}

# hr_remove_aliases ALIAS_LOG: untag only the names hr_chart_images created; the image stays.
hr_remove_aliases() {
    local ref
    [[ -s "${1:-}" ]] || return 0
    while read -r ref; do
        [[ -z "$ref" ]] || docker rmi "$ref" >/dev/null 2>&1 || echo "Scenario H: could not untag $ref" >&2
    done <"$1"
    rm -f "$1"
}
