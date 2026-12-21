#!/bin/bash
# Shared functions for OpenTranscribe offline/Windows build scripts
# Sourced by: build-offline-package.sh, build-windows-installer.sh

# shellcheck source=scripts/lib/log.sh
source "$(dirname "${BASH_SOURCE[0]}")/log.sh"
# shellcheck source=scripts/lib/host.sh
source "$(dirname "${BASH_SOURCE[0]}")/host.sh"

# Create checksums
create_checksums() {
    local dir=$1
    print_info "Creating checksums for verification..."

    (
        cd "$dir" || return 1
        find . -type f ! -name "checksums.sha256" -exec sha256sum {} \; >checksums.sha256
    )

    print_success "Checksums created"
}

#######################
# IMAGE HANDLING
#######################

# offline_infrastructure_images [COMPOSE_FILE] -- the literal `image:` references of the base compose
#   file (default docker-compose.yml), one per line. A line that interpolates a variable, such as the
#   engine's `${OT_ENGINE_IMAGE:-opentranscribe-engine:dev}`, names no image until compose resolves it,
#   so it is skipped: the application images come from each packager's APPLICATION_IMAGES.
offline_infrastructure_images() {
    local compose_file="${1:-docker-compose.yml}"
    if [ ! -f "$compose_file" ]; then
        print_error "$compose_file not found!"
        exit 1
    fi
    awk '/^[[:space:]]*image:/ {
        sub(/^[[:space:]]*image:[[:space:]]*/, ""); sub(/[[:space:]]+$/, ""); gsub(/["\047]/, "")
        if ($0 != "" && $0 !~ /^#/ && index($0, "$") == 0) print
    }' "$compose_file" | sort -u
}

pull_and_save_images() {
    print_header "Pulling and Saving Docker Images"

    local total_images=${#IMAGES[@]}
    local current=0

    for image in "${IMAGES[@]}"; do
        current=$((current + 1))
        local image_file
        image_file=$(echo "$image" | tr '/:' '__')
        local output_path="${PACKAGE_DIR}/docker-images/${image_file}.tar"

        print_info "[$current/$total_images] Processing: $image"

        # Pull image from Docker Hub (unless --local flag is set)
        if [ "$USE_LOCAL_IMAGES" = true ]; then
            print_info "  Using local image (skipping pull)..."
            if ! docker image inspect "$image" &>/dev/null; then
                print_error "  Local image not found: $image"
                print_info "  Please build the image first with: docker compose build"
                exit 1
            fi
        else
            print_info "  Pulling image from Docker Hub..."
            if ! docker pull "$image"; then
                print_error "  Failed to pull $image"
                exit 1
            fi
        fi

        # Save image
        print_info "  Saving image to tar..."
        if ! docker save "$image" -o "$output_path"; then
            print_error "  Failed to save $image"
            exit 1
        fi

        local size
        size=$(get_dir_size "$output_path")
        print_success "  Saved ($size)"
    done

    # Create image metadata
    print_info "Creating image metadata..."
    cat >"${PACKAGE_DIR}/docker-images/metadata.json" <<EOF
{
  "created_at": "$(date -u +"%Y-%m-%dT%H:%M:%SZ")",
  "version": "${VERSION}",
  "images": [
$(for img in "${IMAGES[@]}"; do
        echo "    \"$img\","
    done | sed '$ s/,$//')
  ]
}
EOF

    print_success "All Docker images saved"
}
