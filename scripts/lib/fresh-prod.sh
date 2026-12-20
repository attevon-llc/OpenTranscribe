#!/bin/bash
# `./opentr.sh start prod --fresh <name>`: the production half of --fresh isolation (#1264 item 5).
# Sourced by opentr.sh (it appends to start_app's locals _port_vars/_aux_files/_aux_services and
# reads ENVIRONMENT/BUILD_FLAG/LOCAL_IMAGES_TAG/WITH_PKI_FLAG), never run on its own.
#
# Dev --fresh needs none of this: its base chain is deploy/compose/dev/docker-compose.dev.yml. A prod chain
# also loads deploy/compose/docker-compose.prod.yml (+ local.yml for --build), and optionally the nginx proxy,
# which hard-codes a container_name and publishes 80/443 on the host.

# Host ports deploy/compose/docker-compose.nginx.yml publishes; moved by the same *_PORT-variable route as every
# other port (an overlay `ports:` list would be APPENDED by compose, issue #343).
FRESH_NGINX_PORT_VARS=(
    "NGINX_HTTP_PORT=80"   # nginx redirect listener → :80
    "NGINX_HTTPS_PORT=443" # nginx TLS listener      → :443
)
FRESH_NGINX_SERVICES=(nginx)
# deploy/compose/docker-compose.pki.yml (the PROD PKI overlay) publishes only the mTLS listener; the plain
# PKI_HTTP_PORT belongs to deploy/compose/dev/docker-compose.pki-dev.yml.
FRESH_PKI_PROD_PORT_VARS=("PKI_HTTPS_PORT=5182")
FRESH_PKI_PROD_FILES=(deploy/compose/docker-compose.pki.yml deploy/compose/services/docker-compose.pki-certs.yml scripts/ops/pki/test-certs/pki-test.compose.yml)

# shellcheck source=scripts/lib/fresh-synonyms.sh
source ./scripts/lib/fresh-synonyms.sh

# 0 when add_nginx_overlay will load the proxy (the single predicate for both).
nginx_overlay_wanted() {
    [ -n "${NGINX_SERVER_NAME:-}" ] && [ "${ENVIRONMENT:-}" = "prod" ] && [ -f "deploy/compose/docker-compose.nginx.yml" ]
}

# Record the prod chain and its published ports/names for a fresh deployment (no-op in dev), and
# give the deployment its own synonyms directory.
fresh_prod_dispatch() {
    fresh_synonyms_prepare # per-deployment host state, dev and prod alike (fresh-synonyms.sh)
    [ "${ENVIRONMENT:-}" = "prod" ] || return 0
    _aux_files+=("deploy/compose/docker-compose.prod.yml")
    # --build runs under deploy/compose/docker-compose.local.yml, and its images must not retag the main
    # stack's `:latest` (deploy/compose/docker-compose.prod.yml interpolates OT_IMAGE_TAG).
    # --local-images <tag> runs the release legs already built under that tag (local-images.sh).
    if [ -n "${LOCAL_IMAGES_TAG:-}" ]; then
        _aux_files+=("deploy/compose/docker-compose.local.yml")
        export OT_IMAGE_TAG="$LOCAL_IMAGES_TAG"
    elif [ "${BUILD_FLAG:-}" = "--build" ]; then
        _aux_files+=("deploy/compose/docker-compose.local.yml")
        export OT_IMAGE_TAG="$FRESH_PROJECT"
    fi
    if nginx_overlay_wanted; then
        _port_vars+=("${FRESH_NGINX_PORT_VARS[@]}")
        _aux_services+=("${FRESH_NGINX_SERVICES[@]}")
        _aux_files+=("deploy/compose/docker-compose.nginx.yml")
    fi
    if [ -n "${WITH_PKI_FLAG:-}" ]; then
        _port_vars+=("${FRESH_PKI_PROD_PORT_VARS[@]}")
        _aux_files+=("${FRESH_PKI_PROD_FILES[@]}")
    fi
}
