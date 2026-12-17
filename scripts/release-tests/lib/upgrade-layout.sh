#!/bin/bash
# Install-layout assertions of the Scenario B variants (sourced by upgrade-variants.sh).
#
# Where a release keeps its compose overlays is that release's own business, so nothing here names a
# directory. The expected layout is read from the TARGET's release-manifest.txt (the file list of the
# tree under test), and the migration rule is the manager's (migrate_install_layout in
# opentranscribe.sh): a file the source install has and the target manifest no longer lists moves to
# backups/layout-*. Three claims follow, each printed as one finding per line (empty = holds):
#
#   uv_layout_chain_unlisted   a compose file the chosen chain names that the manifest does not list
#   uv_layout_root_unlisted    a compose file at the install root, other than the base, that the
#                              manifest does not list (it must have moved out)
#   uv_layout_unbacked         a compose file the source had and the manifest dropped that is missing
#                              from backups/layout-* (no such file = no backup required)
#
# A "compose file" is any manifest or root path whose basename ends in .yml or .yaml and contains
# `compose`; the base, docker-compose.yml, is never moved (ot_layout_path_movable).

# uv_manifest_paths MANIFEST -> one listed path per line (comments, blanks and flags dropped).
uv_manifest_paths() {
    [[ -f "$1" ]] || return 0
    awk -F'\t' '/^[[:space:]]*(#|$)/ { next } { gsub(/[[:space:]]/, "", $1); if ($1 != "") print $1 }' "$1"
}

# uv_is_compose_path PATH: a compose file other than the base.
uv_is_compose_path() {
    local base="${1##*/}"
    [[ "$1" != docker-compose.yml && "$base" == *compose*.y*ml ]]
}

# uv_root_compose_files DIR -> the compose files directly in DIR, other than the base.
uv_root_compose_files() {
    local f
    for f in "$1"/*compose*.y*ml; do
        [[ -f "$f" ]] || continue
        uv_is_compose_path "${f##*/}" && printf '%s\n' "${f##*/}"
    done
}

uv_layout_chain_unlisted() {
    local chain="$1" manifest="$2" tok listed
    [[ -n "$chain" ]] || {
        echo "(compose-files printed no chain)"
        return 0
    }
    listed="$(uv_manifest_paths "$manifest")"
    for tok in $chain; do
        tok="${tok#./}"
        [[ "$tok" == "-f" ]] && continue
        grep -Fqx -- "$tok" <<<"$listed" || printf '%s\n' "$tok"
    done
}

uv_layout_root_unlisted() {
    local dir="$1" manifest="$2" listed f
    listed="$(uv_manifest_paths "$manifest")"
    while IFS= read -r f; do
        [[ -n "$f" ]] || continue
        grep -Fqx -- "$f" <<<"$listed" || printf '%s\n' "$f"
    done < <(uv_root_compose_files "$dir")
}

# What the migration had to move is the source's root compose files that the target manifest no longer lists.
uv_layout_unbacked() {
    local source_dir="$1" dir="$2" manifest="$3" f
    while IFS= read -r f; do
        [[ -n "$f" ]] || continue
        compgen -G "$dir/backups/layout-*/$f" >/dev/null || printf '%s\n' "$f"
    done < <(uv_layout_root_unlisted "$source_dir" "$manifest")
}
