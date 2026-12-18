#!/bin/bash
# Shared functions for OpenTranscribe offline/Windows build scripts
# Sourced by: build-offline-package.sh, build-windows-installer.sh

#######################
# COLORS
#######################

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
CYAN='\033[0;36m'
NC='\033[0m' # No Color

#######################
# HELPER FUNCTIONS
#######################

print_header() {
    echo -e "\n${CYAN}================================================================${NC}"
    echo -e "${CYAN}  $1${NC}"
    echo -e "${CYAN}================================================================${NC}\n"
}

print_info() {
    echo -e "${BLUE}[INFO]${NC} $1"
}

print_success() {
    echo -e "${GREEN}[SUCCESS]${NC} $1"
}

print_error() {
    echo -e "${RED}[ERROR]${NC} $1"
}

print_warning() {
    echo -e "${YELLOW}[WARNING]${NC} $1"
}

# Check if command exists
command_exists() {
    command -v "$1" >/dev/null 2>&1
}

# Calculate directory size
get_dir_size() {
    du -sh "$1" 2>/dev/null | cut -f1 || echo "0"
}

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
