#!/usr/bin/env bash
# Sourced by opentr.sh: where a `start`/`reset` gets its images, and the compose files and
# `up` flags that follow from it. One function for both verbs, so they cannot drift.
#
# Owner rule: images are built once and every check runs against those images. `start dev`
# used to pass `--build` on every start and `start prod --build` rebuilt every time, so a test
# wave, a soak and the release checks each ran different image IDs.
#
#   (default)              dev: `up --build`. prod: pull policy of the compose files.
#   --build                prod: build_prod_images, then run them (deploy/compose/docker-compose.local.yml).
#   --pull                 prod: `compose pull` first.
#   --no-build             build and pull nothing: `up --no-build --pull never` (Docker Compose
#                          `up` reference: --no-build "Don't build an image, even if it's
#                          policy"; --pull never). A missing image is an error, never a build.
#   --local-images <tag>   (start only) run the legs `release.sh build` produced, by their bare
#                          `repo:<tag>` tag, which 40-build.sh points at the host leg.
#                          prod: OT_IMAGE_TAG=<tag> + deploy/compose/docker-compose.local.yml, nothing built.
#                          dev:  the dev chain (bind mounts, dev env) on the SHIPPED backend and
#                                engine. The backend leg is tagged as the dev image name (a name,
#                                no new bytes); the engine runs by OT_ENGINE_IMAGE. Only the
#                                dev-only images (Vite frontend, docs dev server), which no
#                                release ships, are built, unless --no-build is given too.
#
# Reads the globals parse_stack_options sets (BUILD_FLAG, NO_BUILD_FLAG, LOCAL_IMAGES_TAG,
# PULL_FLAG, LITE_FLAG, DRY_RUN_FLAG) and ENVIRONMENT; sets COMPOSE_FILES and BUILD_CMD.

# shellcheck source=scripts/lib/dev-image-share.sh
source "$(dirname "${BASH_SOURCE[0]}")/dev-image-share.sh"

IMAGE_SOURCE_NO_BUILD_FLAGS="--no-build --pull never"

image_source_help() {
    echo "  --no-build           - Build and pull nothing: run the images already in the daemon"
    echo "                         (up --no-build --pull never); a missing image is an error"
    echo "  --local-images TAG   - (start only) Run the legs 'release.sh build' made as repo:TAG."
    echo "                         prod: those images, nothing built. dev: the dev chain on the"
    echo "                         shipped backend and engine; only the dev-only frontend/docs build"
}

# parse_stack_options starts from these (it parses `start` and `reset`).
image_source_reset_options() {
    BUILD_FLAG=""
    PULL_FLAG=""
    NO_BUILD_FLAG=""
    LOCAL_IMAGES_TAG=""
}

# parse_stack_options calls this for `--build`, `--pull`, `--no-build` and `--local-images <tag>`, then shifts
# `image_source_option_arity <option>` arguments.
image_source_parse_option() {
    case "$1" in
        --build)
            BUILD_FLAG="--build"
            ;;
        --pull)
            PULL_FLAG="--pull"
            ;;
        --no-build)
            NO_BUILD_FLAG="--no-build"
            ;;
        --local-images)
            if [ $# -lt 2 ] || [ "${2#-}" != "$2" ]; then
                echo "❌ --local-images requires an image tag (e.g. --local-images v0.8.0)" >&2
                exit 2
            fi
            LOCAL_IMAGES_TAG="$2"
            ;;
    esac
}

image_source_option_arity() {
    case "$1" in
        --local-images) echo 2 ;;
        *) echo 1 ;;
    esac
}

image_source_repo() {
    echo "${DOCKERHUB_USERNAME:-davidamacey}/opentranscribe-$1"
}

# Exit 2 on a combination that cannot mean anything; then export the engine image a
# --local-images stack runs (before any --fresh pin, which keeps an OT_ENGINE_IMAGE already set).
# Args: the verb (start|reset).
image_source_init() {
    if [ -n "${LOCAL_IMAGES_TAG:-}" ] && [ "$1" = "reset" ]; then
        echo "❌ 'reset' does not support --local-images (use --no-build to reuse the images already built)." >&2
        exit 2
    fi
    if [ -n "${LOCAL_IMAGES_TAG:-}" ] || [ -n "${NO_BUILD_FLAG:-}" ]; then
        if [ -n "${BUILD_FLAG:-}" ] || [ -n "${PULL_FLAG:-}" ]; then
            echo "❌ --build/--pull cannot be combined with --no-build or --local-images (those run local images only)." >&2
            exit 2
        fi
    fi
    [ -n "${LOCAL_IMAGES_TAG:-}" ] || return 0
    if [ "${ENVIRONMENT:-}" = "dev" ] && [ -n "${LITE_FLAG:-}" ]; then
        echo "❌ start dev --lite --local-images is not supported: use start prod --lite --local-images <tag>." >&2
        exit 2
    fi
    local engine="engine"
    [ -z "${LITE_FLAG:-}" ] || engine="engine-lite"
    export OT_ENGINE_IMAGE
    OT_ENGINE_IMAGE="$(image_source_repo "$engine"):${LOCAL_IMAGES_TAG}"
    if [ -n "${LITE_FLAG:-}" ]; then
        # docker-compose.lite.yml defaults the lite backend to :latest, a stale image on a host that
        # ever pulled one: name the tag under test (D-021: smoke 2d ran :latest and failed).
        export BACKEND_LITE_IMAGE
        BACKEND_LITE_IMAGE="$(image_source_repo backend-lite):${LOCAL_IMAGES_TAG}"
    fi
}

# Sets COMPOSE_FILES (from the base file) and BUILD_CMD. Args: the verb word for the banner.
# shellcheck disable=SC2034  # BUILD_CMD is read by opentr.sh, which sources this file
image_source_select() {
    local verb="$1"
    COMPOSE_FILES="-f docker-compose.yml"
    if [ "${ENVIRONMENT:-}" != "prod" ]; then
        # Development: the dev file, named here (Compose does not load it by itself).
        COMPOSE_FILES="$COMPOSE_FILES -f deploy/compose/dev/docker-compose.dev.yml"
        BUILD_CMD="--build"
        if [ -n "${LOCAL_IMAGES_TAG:-}" ]; then
            echo "🔄 ${verb} in DEVELOPMENT mode on the ${LOCAL_IMAGES_TAG} backend and engine legs..."
            BUILD_CMD="$IMAGE_SOURCE_NO_BUILD_FLAGS"
        elif [ -n "${NO_BUILD_FLAG:-}" ]; then
            echo "🔄 ${verb} in DEVELOPMENT mode on the images already built (--no-build)..."
            BUILD_CMD="$IMAGE_SOURCE_NO_BUILD_FLAGS"
        else
            echo "🔄 ${verb} in DEVELOPMENT mode (deploy/compose/dev/docker-compose.dev.yml)..."
        fi
        return 0
    fi

    # Production: base + prod override. The schema is managed by the one-shot migrate service.
    COMPOSE_FILES="$COMPOSE_FILES -f deploy/compose/docker-compose.prod.yml"
    if [ "${PULL_FLAG:-}" = "--pull" ] && [ -z "${DRY_RUN_FLAG:-}" ]; then
        echo "⬇️  Forcing pull of latest production images from Docker Hub..."
        # shellcheck disable=SC2086 # $COMPOSE_FILES is a pre-split `-f a.yml -f b.yml` word list that must split here
        docker compose $COMPOSE_FILES pull || {
            echo "❌ Failed to pull production images"
            exit 1
        }
    fi
    if [ -n "${LOCAL_IMAGES_TAG:-}" ]; then
        echo "🔄 ${verb} in PRODUCTION mode on the LOCAL images :${LOCAL_IMAGES_TAG} (nothing built or pulled)..."
        export OT_IMAGE_TAG="$LOCAL_IMAGES_TAG"
        COMPOSE_FILES="$COMPOSE_FILES -f deploy/compose/docker-compose.local.yml"
        BUILD_CMD="$IMAGE_SOURCE_NO_BUILD_FLAGS"
    elif [ "${BUILD_FLAG:-}" = "--build" ]; then
        echo "🔄 ${verb} in PRODUCTION mode with LOCAL BUILD (testing before push)..."
        echo "⚠️  Building backend and frontend images locally instead of pulling from Docker Hub"
        [ -n "${DRY_RUN_FLAG:-}" ] || build_prod_images "${LITE_FLAG:-}" # a dry run must not build
        # Local override to prevent pulling from Docker Hub (overrides pull_policy: always).
        COMPOSE_FILES="$COMPOSE_FILES -f deploy/compose/docker-compose.local.yml"
        # Force no-pull at `up` time. pull_policy:never in the override is NOT reliably honored
        # when a service also defines a build: context — `docker compose up` still pulls the
        # referenced image: tag and clobbers the locally-built one. `--pull never` is explicit.
        BUILD_CMD="--pull never"
    elif [ -n "${NO_BUILD_FLAG:-}" ]; then
        echo "🔄 ${verb} in PRODUCTION mode on the images already in the daemon (--no-build)..."
        BUILD_CMD="$IMAGE_SOURCE_NO_BUILD_FLAGS"
    else
        echo "🔄 ${verb} in PRODUCTION mode (pulling from Docker Hub)..."
        BUILD_CMD=""
    fi
}

# The images that must already exist locally for a --local-images start (one per line).
image_source_required() {
    local t="$LOCAL_IMAGES_TAG" backend="backend" engine="engine"
    if [ -n "${LITE_FLAG:-}" ]; then
        backend="backend-lite"
        engine="engine-lite"
    fi
    echo "$(image_source_repo "$backend"):$t"
    echo "$(image_source_repo "$engine"):$t"
    if [ "${ENVIRONMENT:-}" = "prod" ]; then
        echo "$(image_source_repo frontend):$t"
        echo "$(image_source_repo docs):$t"
    fi
}

# Just before `up`: refuse (exit 1, naming every missing image) before compose runs; in dev,
# name the backend leg as the dev image (under --fresh opentranscribe-backend:otfresh-<name>,
# so the shared :latest is never touched) and build only the dev-only images. A dry run prints
# each step instead of taking it. Args: the compose file flags.
image_source_prepare() {
    [ -n "${LOCAL_IMAGES_TAG:-}" ] || return 0
    local img missing=() src dst services active svc want=()
    echo "   OT_ENGINE_IMAGE: ${OT_ENGINE_IMAGE:-} (--local-images ${LOCAL_IMAGES_TAG})"
    [ -z "${BACKEND_LITE_IMAGE:-}" ] || echo "   BACKEND_LITE_IMAGE: ${BACKEND_LITE_IMAGE}"
    while IFS= read -r img; do
        if [ -n "${DRY_RUN_FLAG:-}" ]; then
            echo "   would require local image: $img"
        elif ! docker image inspect "$img" >/dev/null 2>&1; then
            missing+=("$img")
        fi
    done < <(image_source_required)
    if [ "${#missing[@]}" -gt 0 ]; then
        echo "❌ --local-images ${LOCAL_IMAGES_TAG}: these images are not in the local daemon:" >&2
        printf '     - %s\n' "${missing[@]}" >&2
        echo "   Build them once: ./scripts/release/release.sh build ${LOCAL_IMAGES_TAG}" >&2
        exit 1
    fi
    [ "${ENVIRONMENT:-}" = "dev" ] || return 0

    src="$(image_source_repo backend):${LOCAL_IMAGES_TAG}"
    dst="opentranscribe-backend:${OT_DEV_IMAGE_TAG:-latest}"
    if [ -n "${DRY_RUN_FLAG:-}" ]; then
        echo "   would tag: $src -> $dst"
    elif ! docker tag "$src" "$dst"; then
        echo "❌ could not tag $src as $dst" >&2
        exit 1
    fi

    [ -z "${NO_BUILD_FLAG:-}" ] || return 0
    # shellcheck disable=SC2086  # $1 is a space-separated `-f file` list
    services="$(docker compose $1 config --services 2>/dev/null)" || services=""
    # keycloak: the test overlay's tag is a hash of its build context and is built only on demand.
    for svc in frontend docs keycloak; do
        while IFS= read -r active; do
            if [ "$active" = "$svc" ]; then
                want+=("$svc")
                break
            fi
        done <<<"$services"
    done
    [ "${#want[@]}" -gt 0 ] || return 0
    if [ -n "${DRY_RUN_FLAG:-}" ]; then
        echo "   would build the dev-only images: docker compose $1 build ${want[*]}"
        return 0
    fi
    echo "🧱 Building only the dev-only images (${want[*]}); backend and engine are the ${LOCAL_IMAGES_TAG} legs"
    # Once per pipeline run when OT_DEV_IMAGE_SHARE_KEY is set (scripts/lib/dev-image-share.sh).
    dev_images_build "$1" "${want[@]}" || {
        echo "❌ building the dev-only images failed" >&2
        exit 1
    }
}
