#!/usr/bin/env bash
# Sourced by docker-build-push.sh and scripts/lib/prod-images.sh: what an image states about
# itself (OCI labels) and the build time it states, taken from the COMMIT, never the wall clock.
#
# BUILD_TIME used to be `date -u`, so the ENV layer at the end of Dockerfile.prod (and the
# org.opencontainers.image.created label) differed on every build: two builds of one commit got
# two image IDs, a re-run of `release.sh build` silently invalidated the scan and rehearse
# evidence recorded against the first, and a test wave could never prove it ran the images
# the soak and the release checks ran. The commit time is the reproducible-builds convention
# (https://reproducible-builds.org/docs/source-date-epoch/), and SOURCE_DATE_EPOCH is what
# BuildKit uses for the image config's `created` and the history timestamps
# (https://docs.docker.com/build/ci/github-actions/reproducible-builds/,
# https://github.com/moby/buildkit/blob/master/docs/build-repro.md); buildx passes an exported
# SOURCE_DATE_EPOCH to the build as that argument.
#
# APT_SECURITY_REFRESH stays keyed to the DATE (docker-build-push.sh explains why): two builds of
# one commit on the same day are identical; a build the next day refreshes Debian's packages.

# Sets and exports SOURCE_DATE_EPOCH (unless the caller already did) and prints the matching
# UTC ISO-8601 time. Falls back to the wall clock outside a git checkout.
build_time_from_commit() {
    local epoch
    if [ -z "${SOURCE_DATE_EPOCH:-}" ]; then
        epoch="$(git log -1 --format=%ct 2>/dev/null || true)"
        [ -n "$epoch" ] || epoch="$(date -u +%s)"
        export SOURCE_DATE_EPOCH="$epoch"
    fi
    date -u -d "@${SOURCE_DATE_EPOCH}" +%Y-%m-%dT%H:%M:%SZ
}

# OCI provenance labels. Safe on every image — labels need no ARG declaration,
# unlike build args, which warn when the Dockerfile does not declare them.
# These are what makes `docker inspect` able to answer "what is this image?";
# nothing set them before, which is why opentranscribe.sh's label-based version
# fallback always came back empty.
build_identity_labels() {
    printf '%s\n' \
        "--label" "org.opencontainers.image.version=${VERSION_FULL}" \
        "--label" "org.opencontainers.image.revision=${GIT_SHA_FULL}" \
        "--label" "org.opencontainers.image.created=${BUILD_TIME}"
}
