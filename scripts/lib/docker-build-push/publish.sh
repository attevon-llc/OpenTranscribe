#!/usr/bin/env bash
# Published-image handling: repository lookup, cosign signing of pushed images, old partial tag cleanup.
# Sourced by scripts/build/docker-build-push.sh, never run on its own.

# The Docker Hub repository a component publishes to. The one place this script maps a
# component to a repo; an unknown component prints nothing and returns 1.
component_repo() {
    case "$1" in
        backend) echo "${REPO_BACKEND}" ;;
        lite) echo "${REPO_BACKEND_LITE}" ;;
        frontend) echo "${REPO_FRONTEND}" ;;
        docs) echo "${REPO_DOCS}" ;;
        engine) echo "${REPO_ENGINE}" ;;
        engine-*) is_engine_component "$1" && echo "${REPO_ENGINE}${1#engine}" ;;
        *) return 1 ;;
    esac
}

# Sign what push mode just published, by registry digest (never by tag), once per distinct
# digest.
# Args: the built component names. Exits 1 if any signature could not be made: the images are
# already on the registry at that point, so say so.
sign_pushed_images() {
    if [ "${DRY_RUN}" = "true" ]; then
        print_warning "DRY_RUN=true - nothing was pushed, so nothing is signed"
        return 0
    fi
    local component repo tags=() tag failed=()
    for component in "$@"; do
        repo="$(component_repo "${component}")" || continue
        tags+=("${repo}:${VERSION_FULL}")
        if [ "${PUSH_LATEST}" = "true" ]; then
            tags+=("${repo}:latest")
        fi
    done
    for tag in "${tags[@]}"; do
        print_info "Signing ${tag}"
        imgsign_sign_tag "${tag}" || failed+=("${tag}")
    done
    if [ ${#failed[@]} -gt 0 ]; then
        print_error "Signing failed for: ${failed[*]} (these images are already pushed and UNSIGNED)"
        exit 1
    fi
    print_success "Signed ${#tags[@]} tag(s) by digest; verify with: cosign verify --key <a public key in security/keys/> <image>:<tag>"
}

# Function to delete old partial version tags from Docker Hub
cleanup_old_tags() {
    print_info "Cleaning up old partial version tags from Docker Hub..."
    print_info "This will delete vX and vX.X style tags (keeping latest and vX.Y.Z)"

    # Get Docker Hub token
    print_info "Authenticating with Docker Hub..."
    local token
    token=$(curl -s -X POST "https://hub.docker.com/v2/users/login/" \
        -H "Content-Type: application/json" \
        -d "{\"username\":\"${DOCKERHUB_USERNAME}\",\"password\":\"$(docker-credential-desktop get <<<'https://index.docker.io/v1/' 2>/dev/null | jq -r .Secret 2>/dev/null || echo '')\"}" \
        2>/dev/null | jq -r .token 2>/dev/null)

    if [ -z "$token" ] || [ "$token" = "null" ]; then
        print_warning "Could not get Docker Hub token automatically."
        print_info "Please delete tags manually via Docker Hub web interface:"
        print_info "  Backend: https://hub.docker.com/r/${DOCKERHUB_USERNAME}/opentranscribe-backend/tags"
        print_info "  Frontend: https://hub.docker.com/r/${DOCKERHUB_USERNAME}/opentranscribe-frontend/tags"
        print_info ""
        print_info "Tags to delete (partial versions):"
        print_info "  - v0, v0.1, v0.2 (and similar)"
        print_info "  - Any commit SHA tags (e.g., 14accb6)"
        return 1
    fi

    # Function to delete a tag
    delete_tag() {
        local repo=$1
        local tag=$2
        print_info "Deleting ${repo}:${tag}..."
        local response
        response=$(curl -s -X DELETE \
            "https://hub.docker.com/v2/repositories/${DOCKERHUB_USERNAME}/${repo}/tags/${tag}/" \
            -H "Authorization: Bearer ${token}" \
            -w "%{http_code}")
        if [ "$response" = "204" ]; then
            print_success "Deleted ${repo}:${tag}"
        else
            print_warning "Failed to delete ${repo}:${tag} (may not exist)"
        fi
    }

    # List of partial version tags to delete.
    #
    # ⚠️ `buildcache-*` (BUILD_CACHE_REGISTRY, see build_cache_args) must never be deleted
    # here: those tags ARE the shared layer cache, not release artifacts. Neither the
    # literal list below nor the `^[a-f0-9]{7,8}$` SHA pattern can match one today —
    # verified, not assumed — but any future broadening of either must keep them out.
    local partial_tags=("v0" "v0.1" "v0.2")

    # Also find and delete commit SHA tags (7-8 character hex strings)
    print_info "Fetching existing tags..."
    for repo in "opentranscribe-backend" "opentranscribe-frontend"; do
        print_info "Processing ${repo}..."

        # Get all tags
        local tags_json
        tags_json=$(curl -s "https://hub.docker.com/v2/repositories/${DOCKERHUB_USERNAME}/${repo}/tags/?page_size=100" \
            -H "Authorization: Bearer ${token}" 2>/dev/null)

        # Delete partial version tags
        for tag in "${partial_tags[@]}"; do
            if echo "$tags_json" | jq -r '.results[].name' 2>/dev/null | grep -q "^${tag}$"; then
                delete_tag "$repo" "$tag"
            fi
        done

        # Delete commit SHA tags (7-8 hex characters)
        local sha_tags
        sha_tags=$(echo "$tags_json" | jq -r '.results[].name' 2>/dev/null | grep -E '^[a-f0-9]{7,8}$' || true)
        for tag in $sha_tags; do
            delete_tag "$repo" "$tag"
        done
    done

    print_success "Cleanup complete!"
    print_info "Remaining tags should be: latest, vX.Y.Z versions"
}
