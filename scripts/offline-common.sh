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
# MODEL SELECTION
#######################

select_whisper_model_for_offline() {
    print_header "Whisper Model Selection"

    # Detect GPU if available for recommendation
    local RECOMMENDED_MODEL="large-v3-turbo"
    local RECOMMENDATION_REASON="6x faster than large-v3, excellent accuracy - recommended for offline deployments"
    local GPU_MEMORY=""

    if command -v nvidia-smi &>/dev/null && nvidia-smi &>/dev/null; then
        GPU_MEMORY=$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits -i "${GPU_DEVICE_ID:-0}" 2>/dev/null)
        if [ -n "$GPU_MEMORY" ]; then
            if [[ $GPU_MEMORY -gt 16000 ]]; then
                RECOMMENDED_MODEL="large-v3-turbo"
                RECOMMENDATION_REASON="High-end GPU detected (${GPU_MEMORY}MB VRAM) - 6x faster than large-v3, excellent accuracy"
            elif [[ $GPU_MEMORY -gt 8000 ]]; then
                RECOMMENDED_MODEL="large-v3-turbo"
                RECOMMENDATION_REASON="Mid-range GPU detected (${GPU_MEMORY}MB VRAM) - 6x faster than large-v3, excellent accuracy"
            elif [[ $GPU_MEMORY -gt 4000 ]]; then
                RECOMMENDED_MODEL="medium"
                RECOMMENDATION_REASON="Entry-level GPU detected (${GPU_MEMORY}MB VRAM)"
            else
                RECOMMENDED_MODEL="small"
                RECOMMENDATION_REASON="Low-memory GPU detected (${GPU_MEMORY}MB VRAM)"
            fi
        fi
    fi

    echo -e "${BLUE}Available Whisper Models:${NC}"
    echo ""
    echo "  Model            VRAM     English    Multilingual  Translate  Notes"
    echo "  ──────────────────────────────────────────────────────────────────────────────"
    echo "  tiny              ~1GB     Low        Low           Yes        Fastest, lowest accuracy"
    echo "  base              ~1GB     Fair       Fair          Yes        Very fast"
    echo "  small             ~2GB     Good       Good          Yes        Good balance for CPU"
    echo "  medium            ~5GB     Better     Better        Yes        Good balance for GPU"
    echo "  large-v2          ~10GB    Excellent  Good          Yes        Legacy, supports translation"
    echo "  large-v3          ~10GB    Excellent  Best          Yes        Best for non-English & translation"
    echo "  large-v3-turbo    ~6GB     Excellent  Good*         No         6x faster (recommended)"
    echo ""
    echo -e "${GREEN}Recommendation: ${RECOMMENDED_MODEL}${NC}"
    echo "  Reason: ${RECOMMENDATION_REASON}"
    echo ""
    echo -e "${YELLOW}IMPORTANT for Offline Deployments:${NC}"
    echo "  • Choose based on the GPU that will be used on the target system"
    echo "  • The selected model will be included in the offline package"
    echo "  • You cannot download a different model after deployment without internet"
    echo "  • Consider the target system's GPU memory, not your current build system"
    echo ""

    # Check if WHISPER_MODEL is already set in environment
    if [ -n "$WHISPER_MODEL" ]; then
        print_info "WHISPER_MODEL already set to: $WHISPER_MODEL"
        read -p "Use this model or select a different one? (y/N): " -n 1 -r
        echo
        if [[ $REPLY =~ ^[Yy]$ ]]; then
            print_success "Using model: $WHISPER_MODEL"
            return 0
        fi
    fi

    # Prompt user for model selection
    while true; do
        read -r -p "Select model for offline package (tiny/base/small/medium/large-v2/large-v3/large-v3-turbo) [${RECOMMENDED_MODEL}]: " user_model

        # Use recommended if user just presses Enter
        if [ -z "$user_model" ]; then
            WHISPER_MODEL="$RECOMMENDED_MODEL"
            break
        fi

        # Validate input
        case "$user_model" in
            tiny | base | small | medium | large-v1 | large-v2 | large-v3 | large-v3-turbo)
                WHISPER_MODEL="$user_model"
                break
                ;;
            *)
                print_error "Invalid model. Please choose: tiny, base, small, medium, large-v2, large-v3, or large-v3-turbo"
                ;;
        esac
    done

    echo ""
    print_success "Selected model for offline package: ${WHISPER_MODEL}"
    if [ "$WHISPER_MODEL" != "$RECOMMENDED_MODEL" ]; then
        print_warning "Note: You selected a different model than recommended"
    fi

    # Export for use in download_models
    export WHISPER_MODEL
    echo ""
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
