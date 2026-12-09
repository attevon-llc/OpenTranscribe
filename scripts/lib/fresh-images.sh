#!/usr/bin/env bash
# Sourced by opentr.sh: the image tags a --fresh deployment owns, for `fresh-destroy`.
#
# A --fresh build writes `opentranscribe-{backend,frontend,docs}:otfresh-<name>` (start_app
# exports OT_DEV_IMAGE_TAG="$FRESH_PROJECT") and the engine as `opentranscribe-engine:otfresh-<name>`
# (engine_fresh_pin). Without reclaiming them every fresh deployment that ever built leaves
# multi-GB images behind forever (#759). Matched on the TAG being exactly this project's name,
# so `:latest` and every other deployment's tag are structurally unreachable from here.
#
# `fresh-destroy <name> --keep-images` keeps them: a fresh DATABASE is legitimately needed again
# (the first-run wizard test needs a never-initialised stack), the images are not. The release
# `test` stage and the GPU soak tear a stack down and start it again on the SAME images
# (`start ... --no-build`), so the owner rule "build once" holds across the teardown.

# fresh_images_list <project>  -> `repo:tag` lines, sorted, unique
fresh_images_list() {
    docker images --filter "reference=*:$1" --format '{{.Repository}}:{{.Tag}}' 2>/dev/null | sort -u || true
}

# fresh_images_announce <project> <keep: yes|"">  (the confirmation listing)
fresh_images_announce() {
    local imgs
    imgs="$(fresh_images_list "$1")"
    [ -n "$imgs" ] || return 0
    if [ "$2" = "yes" ]; then
        echo "   Project-scoped image tags KEPT (--keep-images):"
    else
        echo "   Project-scoped image tags to remove:"
    fi
    echo "$imgs" | sed 's/^/     - /'
}

# fresh_images_reclaim <project> <keep: yes|"">
# `docker compose down --rmi local` is NOT a substitute: it removes images the compose chain can
# still see, and a fresh deployment whose overlay has already been deleted, or which was built and
# then stopped, leaves tags the chain no longer resolves. Re-resolved here rather than reusing the
# list shown before the confirmation prompt, so a build that finished in between is still caught.
# `docker rmi` on a tag UNTAGS when other tags share the image id, so this cannot delete an image
# `:latest` still points at.
fresh_images_reclaim() {
    [ "$2" = "yes" ] && return 0
    local imgs
    imgs="$(fresh_images_list "$1")"
    if [ -n "$imgs" ]; then
        echo "$imgs" | xargs -r docker rmi 2>/dev/null || true
    fi
}
