#!/bin/bash
# Sourced by scripts/lib/image-source.sh: build the dev-only images (frontend, docs, keycloak test)
# once per pipeline run instead of once per fresh stack.
#
# A `--local-images` dev stack builds its dev-only images itself (`docker compose build frontend docs
# keycloak`): every shard, e2e stack and overlay stack of one run repeated that, about a minute each on
# this host's network-backed docker root, though the context is the same tree. With a share key
# (OT_DEV_IMAGE_SHARE_KEY, set from OT_PIPELINE_RUN_ID by the fresh-stack bring-up) the first stack
# builds and tags `<repo>:otrun-<key>`; later stacks tag that image as their own project tag and build
# nothing. Images are immutable, and each stack still owns its OWN tag (`fresh-destroy` untags only
# that), so nothing mutable is shared. The keycloak test image is already content-addressed (its tag
# is a hash of its build context, test_keycloak_image_tag_tracks_dockerfile.py), so an existing tag is
# reused as is. No share key: every stack builds, as before.

# dev_image_share_tag <image-ref>: the run's shared tag for that image's repository, or non-zero.
dev_image_share_tag() {
    local key="${OT_DEV_IMAGE_SHARE_KEY:-}"
    [ -n "$key" ] || return 1
    echo "${1%:*}:otrun-${key//[^A-Za-z0-9_.-]/-}"
}

# dev_image_ref <service> <compose -f words>: the image name the compose files give the service.
dev_image_ref() {
    local -a compose_words
    read -ra compose_words <<<"$2"
    docker compose "${compose_words[@]}" config --format json 2>/dev/null |
        jq -r --arg s "$1" '.services[$s].image // empty'
}

# dev_images_to_build <compose -f words> <service>...: print, one per line, the services that still
# need a build; the others were satisfied here (a shared image tagged as this stack's own, or an
# existing content-tagged keycloak image).
dev_images_to_build() {
    local files="$1" svc ref shared
    shift
    for svc in "$@"; do
        ref="$(dev_image_ref "$svc" "$files")"
        if [ -z "$ref" ]; then
            echo "$svc"
        elif [ "$svc" = keycloak ]; then
            docker image inspect "$ref" >/dev/null 2>&1 || echo "$svc"
        elif shared="$(dev_image_share_tag "$ref")" && docker image inspect "$shared" >/dev/null 2>&1; then
            docker tag "$shared" "$ref" || echo "$svc"
        else
            echo "$svc"
        fi
    done
}

# dev_images_publish <compose -f words> <service>...: after a build, name each frontend/docs image
# with the run's shared tag so the next stack finds it.
dev_images_publish() {
    local files="$1" svc ref shared
    shift
    for svc in "$@"; do
        [ "$svc" = keycloak ] && continue
        ref="$(dev_image_ref "$svc" "$files")"
        [ -n "$ref" ] || continue
        shared="$(dev_image_share_tag "$ref")" || continue
        docker tag "$ref" "$shared" || return 1
    done
}

# dev_images_build <compose -f words> <service>...: the shared build. With a share key the whole
# check-build-publish runs under one lock, so concurrent stacks of a run build once and the rest wait
# and tag. Returns the build's status.
dev_images_build() {
    local files="$1" lock_dir lock_fd=-1 rc=0
    shift
    local -a todo=() compose_files
    read -ra compose_files <<<"$files"
    if [ -n "${OT_DEV_IMAGE_SHARE_KEY:-}" ] && command -v flock >/dev/null 2>&1; then
        lock_dir="${OT_DEV_IMAGE_LOCK_DIR:-.release/.dev-images}"
        mkdir -p "$lock_dir" && exec {lock_fd}>"$lock_dir/${OT_DEV_IMAGE_SHARE_KEY//[^A-Za-z0-9_.-]/-}.lock" &&
            flock "$lock_fd" || lock_fd=-1
    fi
    mapfile -t todo < <(dev_images_to_build "$files" "$@")
    if [ "${#todo[@]}" -eq 0 ]; then
        echo "   dev-only images already built for this run (${*}); nothing to build"
    else
        echo "🧱 Building only the dev-only images (${todo[*]})"
        docker compose "${compose_files[@]}" build "${todo[@]}" || rc=$?
        [ "$rc" -ne 0 ] || dev_images_publish "$files" "${todo[@]}" || rc=$?
    fi
    [ "$lock_fd" -lt 0 ] || exec {lock_fd}>&-
    return "$rc"
}
