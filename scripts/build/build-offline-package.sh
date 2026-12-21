#!/bin/bash
set -e

# OpenTranscribe Offline Package Builder
# Creates a complete offline installation package for air-gapped deployments
# Usage: ./scripts/build/build-offline-package.sh [version] [--local]
#
# Options:
#   version    Package version, with or without a leading v (default: git short hash)
#   --local    Use locally built Docker images instead of pulling from Docker Hub

# Environment:
#   OFFLINE_MODEL_CACHE_SOURCE  an earlier provisioned model cache (the directory that holds engine/).
#                               Its files are hard-linked into the build's cache first, so only the
#                               missing model sets download; every set is still verified. Default: none.
#   MODEL_CACHE_DIR             the build machine's model cache (default ./models)
#   OT_ENGINE_STREAMING_MODELS  false builds the package without the NVIDIA streaming models (also read
#                               from .env). Any other reason to leave them out stops the build.
#
# Source shared functions (colors, print helpers, model selection)
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/lib/offline-common.sh
source "${SCRIPT_DIR}/../lib/offline-common.sh"
# shellcheck source=scripts/lib/streaming-optin.sh
source "${SCRIPT_DIR}/../lib/streaming-optin.sh"
# shellcheck source=scripts/lib/search-tokenizer.sh
source "${SCRIPT_DIR}/../lib/search-tokenizer.sh"

# Parse command line arguments
# shellcheck disable=SC2034 # used by sourced offline-common.sh
USE_LOCAL_IMAGES=false
VERSION=""

for arg in "$@"; do
    case $arg in
        --local)
            # shellcheck disable=SC2034 # used by sourced offline-common.sh
            USE_LOCAL_IMAGES=true
            shift
            ;;
        *)
            # Assume it's the version if not a flag
            if [ -z "$VERSION" ]; then
                VERSION="$arg"
            fi
            ;;
    esac
done

# Configuration
VERSION="${VERSION:-$(git rev-parse --short HEAD)}"
# The package name below adds its own `v`; accept `v2.1.0` and `2.1.0` alike (`vv2.1.0` otherwise).
VERSION="${VERSION#v}"
PACKAGE_NAME="opentranscribe-offline-v${VERSION}"
BUILD_DIR="./offline-package-build/linux"
PACKAGE_DIR="${BUILD_DIR}/${PACKAGE_NAME}"

#######################
# PRE-FLIGHT CHECKS
#######################

preflight_checks() {
    print_header "Pre-flight Checks"

    # Check for required commands
    local missing_commands=()

    for cmd in docker git tar xz; do
        if ! command_exists "$cmd"; then
            missing_commands+=("$cmd")
        fi
    done

    if [ ${#missing_commands[@]} -ne 0 ]; then
        print_error "Missing required commands: ${missing_commands[*]}"
        exit 1
    fi

    print_success "All required commands available"

    # Check Docker is running
    if ! docker info >/dev/null 2>&1; then
        print_error "Docker is not running"
        exit 1
    fi

    print_success "Docker is running"

    # Check disk space (need at least 80GB free for build)
    local available_space
    available_space=$(df -BG . | tail -1 | awk '{print $4}' | sed 's/G//')
    if [ "$available_space" -lt 80 ]; then
        print_warning "Less than 80GB free space available (${available_space}GB)"
        print_warning "Package building may fail if you run out of space"
        read -p "Continue anyway? (y/N) " -n 1 -r
        echo
        if [[ ! $REPLY =~ ^[Yy]$ ]]; then
            exit 1
        fi
    else
        print_success "Sufficient disk space available (${available_space}GB)"
    fi

    print_success "Pre-flight checks passed"
}

#######################
# IMAGE EXTRACTION
#######################

extract_docker_images() {
    print_header "Extracting Docker Images from Configuration"

    print_info "Source: docker-compose.yml (single source of truth)"

    # Get infrastructure images from main docker-compose.yml
    mapfile -t INFRASTRUCTURE_IMAGES < <(offline_infrastructure_images docker-compose.yml)

    # Add production application images (these use 'build:' in dev, pre-built images in prod)
    #
    # OT_IMAGE_TAG (issue #781/N7), unset defaults to "latest" — today's behaviour, unchanged.
    # Without it, a developer building a package for v0.5.0 after v0.6.0 has shipped has no
    # way to pin WHICH version gets pulled/saved here: ":latest" on Docker Hub always means
    # "newest", never "the version I'm packaging". copy_configuration()'s image-sync loop
    # rewrites the packaged deploy/compose/docker-compose.offline.yml to match this same tag, so what gets
    # `docker load`ed and what the compose file asks for stay consistent.
    APPLICATION_IMAGES=(
        "davidamacey/opentranscribe-backend:${OT_IMAGE_TAG:-latest}"
        "davidamacey/opentranscribe-frontend:${OT_IMAGE_TAG:-latest}"
        "davidamacey/opentranscribe-docs:${OT_IMAGE_TAG:-latest}"
        "davidamacey/opentranscribe-engine:${OT_IMAGE_TAG:-latest}"
    )

    # Combine all images
    IMAGES=("${APPLICATION_IMAGES[@]}" "${INFRASTRUCTURE_IMAGES[@]}")

    if [ ${#IMAGES[@]} -eq 0 ]; then
        print_error "No images found!"
        exit 1
    fi

    print_success "Found ${#IMAGES[@]} images to package:"
    print_info "Application images (pre-built for production):"
    for img in "${APPLICATION_IMAGES[@]}"; do
        print_info "  - $img"
    done
    print_info "Infrastructure images (from docker-compose.yml):"
    for img in "${INFRASTRUCTURE_IMAGES[@]}"; do
        print_info "  - $img"
    done
    echo
}

#######################
# SETUP
#######################

setup_directories() {
    print_header "Setting Up Build Environment"

    # Clean old build if exists
    if [ -d "$BUILD_DIR" ]; then
        print_warning "Removing existing build directory..."
        rm -rf "$BUILD_DIR"
    fi

    # Create directory structure
    print_info "Creating directory structure..."
    mkdir -p "${PACKAGE_DIR}/docker-images"
    mkdir -p "${PACKAGE_DIR}/models/huggingface"
    mkdir -p "${PACKAGE_DIR}/models/nltk_data"
    # The search synonyms rule file's directory (#1076 SQ-L): the backend writes it, OpenSearch
    # reads it. Created here so dockerd never makes it root-owned on first start.
    mkdir -p "${PACKAGE_DIR}/models/opensearch-synonyms"
    # The engine's verified model sets (`ot-engine models pull/verify`, scripts/ops/download-models.sh
    # download_engine_models). Copied in download_models() from the build machine's cache.
    mkdir -p "${PACKAGE_DIR}/models/engine"
    # Breached-password list (SHA-1 hashes, built from Have I Been Pwned). The backend reads
    # it from models/password-blocklist/; absent is fine (the check is skipped).
    mkdir -p "${PACKAGE_DIR}/models/password-blocklist"
    mkdir -p "${PACKAGE_DIR}/config"
    mkdir -p "${PACKAGE_DIR}/database"
    mkdir -p "${PACKAGE_DIR}/scripts"

    print_success "Directory structure created"
}

# pull_and_save_images() is provided by offline-common.sh

#######################
# AI MODELS
#######################

# Seeds the build machine's model cache ($2) from an earlier, already provisioned one ($1), so a
# package build does not download every set again (pipeline plan I-6). Files are HARD-LINKED (a copy
# where the two directories are on different filesystems) and never overwritten; a linked half-written
# `.partial` file is removed from the cache again. Not carried over: the licence acceptances (the builder's are not the
# operator's), tune and CUDA caches (keyed to the source host), and the provisioning marker, which
# only `models verify` may write. Nothing here is trusted: download-models.sh then pulls whatever is
# missing or does not match its pinned sha256 (a pull replaces a file by renaming a `.partial` over it,
# so the source's inode is never rewritten) and `models verify` re-hashes every set.
seed_model_cache_from_source() {
    local source="$1" cache="$2" entry name
    if [ ! -d "$source/engine" ]; then
        print_error "OFFLINE_MODEL_CACHE_SOURCE=$source has no engine/ directory (expected a model cache provisioned by scripts/ops/download-models.sh)"
        exit 1
    fi
    mkdir -p "$cache/engine" "$cache/nltk_data"
    if [ "$(cd "$source" && pwd -P)" = "$(cd "$cache" && pwd -P)" ]; then
        print_info "OFFLINE_MODEL_CACHE_SOURCE is the model cache itself; nothing to seed"
        return 0
    fi
    print_info "Seeding $cache from $source (hard links; only what is missing is downloaded)..."
    # `cp -an` keeps what the cache already has; `-l` links instead of copying, with a plain copy as the
    # fallback across filesystems. Seeding only saves downloads: a file that is missing afterwards is
    # simply pulled, so a failed link is a warning, not an error.
    for entry in "$source/engine"/* "$source/engine"/.[!.]*; do
        [ -e "$entry" ] || continue
        name="$(basename "$entry")"
        case "$name" in
            licences | tune | cuda-cache | engine-provision.json | *.partial) continue ;;
        esac
        cp -aln "$entry" "$cache/engine/" 2>/dev/null || cp -an "$entry" "$cache/engine/" 2>/dev/null ||
            print_warning "Could not seed $name from $source; it will be downloaded"
    done
    if [ -d "$source/nltk_data" ]; then
        cp -aln "$source/nltk_data"/. "$cache/nltk_data/" 2>/dev/null || cp -an "$source/nltk_data"/. "$cache/nltk_data/" 2>/dev/null ||
            print_warning "Could not seed nltk_data from $source; it will be downloaded"
    fi
    find "$cache/engine" -name '*.partial' -links +1 -delete
}

# The package carries the NVIDIA streaming models for live transcription (owner ruling): the
# installing machine has no network to fetch them. Only an explicit OT_ENGINE_STREAMING_MODELS=false
# leaves them out; anything else that would (a lite or CPU-only build host's .env) stops the build.
PACKAGE_STREAMING_MODELS=true

# Called before the images are pulled: asks the downloader, so the build and the download agree on
# what the environment and .env say.
require_streaming_models_choice() {
    local off
    off="$(bash "$(pwd)/scripts/ops/download-models.sh" --streaming-off-reason)" || exit 1
    case "$off" in
        "") return 0 ;;
        OT_ENGINE_STREAMING_MODELS=false)
            PACKAGE_STREAMING_MODELS=false
            print_warning "$off: the package is built without the NVIDIA streaming models"
            return 0
            ;;
    esac
    print_error "The NVIDIA streaming models would be left out of this package: $off"
    print_info "Causes, in the environment or .env: DEPLOYMENT_MODE=lite, FORCE_CPU_MODE=true,"
    print_info "DETECTED_DEVICE=cpu or DETECTED_DEVICE=mps."
    print_info "Override it for this build (the environment wins over .env, e.g. FORCE_CPU_MODE=false),"
    print_info "or set OT_ENGINE_STREAMING_MODELS=false to build a package without them."
    exit 1
}

# Offline, the backend reads the search embedder's tokenizer.json only from the engine's verified set
# (scripts/lib/search-tokenizer.sh): a package without it transcribes but never finds anything.
require_search_tokenizer_in_package() {
    local problems line
    problems="$(ot_search_tokenizer_problems "${PACKAGE_DIR}/models/engine")"
    [ -n "$problems" ] || return 0
    print_error "The package cannot serve search embeddings offline:"
    while IFS= read -r line; do print_error "  $line"; done <<<"$problems"
    print_info "Re-run scripts/ops/download-models.sh against the build cache, then rebuild the package."
    exit 1
}

require_streaming_models_in_package() {
    [ "$PACKAGE_STREAMING_MODELS" = true ] || return 0
    local missing
    missing="$(ot_streaming_missing_sets "${PACKAGE_DIR}/models/engine" "$(pwd)/engine/models/manifest.toml")"
    [ -n "$missing" ] || return 0
    print_error "The package lacks the NVIDIA streaming model set(s): $(echo $missing)"
    exit 1
}

download_models() {
    print_header "Provisioning AI Models"

    # One provisioning path for every install: scripts/ops/download-models.sh pulls, converts, exports
    # and verifies the engine's pinned model sets (`ot-engine models ...`, in the engine image)
    # and fetches the NLTK corpora. It runs against the build machine's own model cache and is
    # idempotent, so a cache provisioned earlier is only re-verified. No Hugging Face token is
    # needed: every set is ungated.
    local model_cache="${MODEL_CACHE_DIR:-./models}"
    if [ -n "${OFFLINE_MODEL_CACHE_SOURCE:-}" ]; then
        seed_model_cache_from_source "$OFFLINE_MODEL_CACHE_SOURCE" "$model_cache"
    fi
    print_info "Provisioning the engine's models into ${model_cache} (several GB on a first run)..."
    if ! bash "$(pwd)/scripts/ops/download-models.sh" "${model_cache}"; then
        print_error "Model provisioning failed; an offline package without verified engine models never becomes ready"
        exit 1
    fi

    # engine-provision.json is what `models verify` writes; without it the air-gapped engine never
    # becomes ready and there is no other pipeline to fall back to.
    print_info "Copying models to package..."
    if [ ! -s "${model_cache}/engine/engine-provision.json" ]; then
        print_error "No verified engine models at ${model_cache}/engine (engine-provision.json missing)"
        exit 1
    fi
    cp -R "${model_cache}/engine"/. "${PACKAGE_DIR}/models/engine/"
    # The builder's licence acceptances are not the installing operator's (plan D15).
    rm -rf "${PACKAGE_DIR}/models/engine/licences"
    print_info "  Copied verified engine models"
    require_streaming_models_in_package
    require_search_tokenizer_in_package

    if [ -d "${model_cache}/nltk_data" ] && [ "$(ls -A "${model_cache}/nltk_data" 2>/dev/null)" ]; then
        cp -R "${model_cache}/nltk_data"/. "${PACKAGE_DIR}/models/nltk_data/"
        print_info "  Copied NLTK data files"
    else
        print_warning "No NLTK data found to copy"
    fi

    local temp_model_cache="${BUILD_DIR}/temp_models"

    # Breached-password list. Optional (set INCLUDE_PASSWORD_BLOCKLIST=false to skip): it
    # needs a few hours of API calls, and an air-gapped host cannot fetch it for itself.
    if [ "${INCLUDE_PASSWORD_BLOCKLIST:-true}" = "true" ]; then
        print_info "Building the breached-password list (a few hours; resumable)..."
        mkdir -p "${temp_model_cache}/password-blocklist"
        if docker run --rm \
            --user "$(id -u):$(id -g)" \
            -e MODELS_DIR=/app/models \
            -v "${temp_model_cache}/password-blocklist:/app/models/password-blocklist" \
            "davidamacey/opentranscribe-backend:${OT_IMAGE_TAG:-latest}" \
            python -m app.scripts.build_password_blocklist; then
            cp -R "${temp_model_cache}/password-blocklist"/*.txt \
                "${temp_model_cache}/password-blocklist"/*.json \
                "${PACKAGE_DIR}/models/password-blocklist/"
            print_info "  Copied breached-password list"
        else
            print_warning "Breached-password list could not be built - the package will not include it."
            print_warning "Install later with: ./opentranscribe.sh download-models password-blocklist"
        fi
    else
        print_info "Skipping breached-password list (INCLUDE_PASSWORD_BLOCKLIST=false)"
    fi

    rm -rf "${temp_model_cache}"

    local model_size
    model_size=$(get_dir_size "${PACKAGE_DIR}/models")
    print_success "Models provisioned and packaged ($model_size)"
}

#######################
# CONFIGURATION FILES
#######################

copy_configuration() {
    print_header "Copying Configuration Files"

    # Copy base docker-compose.yml
    print_info "Copying base docker-compose.yml..."
    cp docker-compose.yml "${PACKAGE_DIR}/config/docker-compose.yml"
    offline_strip_image_digests "${PACKAGE_DIR}/config/docker-compose.yml"
    # The package's config/ folder mirrors the repo and the install (decision D2): overlays
    # sit under deploy/compose/ beside the base file.
    mkdir -p "${PACKAGE_DIR}/config/deploy/compose"

    # Copy deploy/compose/docker-compose.gpu-scale.yml for multi-GPU support
    print_info "Copying deploy/compose/docker-compose.gpu-scale.yml (multi-GPU scaling)..."
    cp deploy/compose/docker-compose.gpu-scale.yml "${PACKAGE_DIR}/config/deploy/compose/docker-compose.gpu-scale.yml"

    # The engine's GPU reservation. docker-compose.yml already runs ot-engine in every stack;
    # opentr-offline.sh loads this file next to the GPU overlay on a host with nvidia-smi.
    # Copied unconditionally like every other overlay: this function COPIES files into a
    # package, it never selects a chain (test_compose_bringup_delegation).
    print_info "Copying deploy/compose/docker-compose.engine-gpu.yml (engine GPU reservation)..."
    cp deploy/compose/docker-compose.engine-gpu.yml "${PACKAGE_DIR}/config/deploy/compose/docker-compose.engine-gpu.yml"

    # Sync infrastructure image versions from docker-compose.yml to deploy/compose/docker-compose.offline.yml
    print_info "Syncing infrastructure image versions to deploy/compose/docker-compose.offline.yml..."

    # Create temporary copy of offline compose
    local temp_compose="${PACKAGE_DIR}/config/deploy/compose/docker-compose.offline.yml"
    cp deploy/compose/docker-compose.offline.yml "$temp_compose"

    # Extract and sync each infrastructure image version
    for img in "${INFRASTRUCTURE_IMAGES[@]}"; do
        # Get service name and image (e.g., postgres:17.12-alpine -> postgres and full image)
        local service_name
        service_name=$(echo "$img" | cut -d: -f1 | cut -d/ -f1)

        # Update the image line in offline compose file for this service
        # Find the service block and update its image line
        sed -i "s|image: ${service_name}[:/][^ ]*|image: ${img}|g" "$temp_compose"
    done

    print_success "Infrastructure images synced (base + offline override pattern)"

    # Sync application image versions too (issue #781/N7). deploy/compose/docker-compose.offline.yml's own
    # header explains why the file in THIS REPO stays literal `:latest`: build-offline-package
    # `docker save`s and install-offline-package.sh `docker load`s back under the SAME tags,
    # so `:latest` is what an air-gapped install actually has on disk when OT_IMAGE_TAG is
    # unset. But when a developer DOES set OT_IMAGE_TAG (to pin which version got pulled and
    # saved above), the PACKAGED copy must ask for that same tag — otherwise the package loads
    # image `davidamacey/opentranscribe-backend:v0.5.0` and then every service definition in
    # its own deploy/compose/docker-compose.offline.yml still asks for `:latest`, which was never loaded, and
    # `pull_policy: never` means compose has nowhere left to get it from.
    for repo in opentranscribe-backend opentranscribe-frontend opentranscribe-docs opentranscribe-engine; do
        sed -i "s|davidamacey/${repo}:latest|davidamacey/${repo}:${OT_IMAGE_TAG:-latest}|g" "$temp_compose"
    done

    print_success "Application image tags synced to OT_IMAGE_TAG=${OT_IMAGE_TAG:-latest}"

    # Copy .env.example file (required by installation script)
    print_info "Copying .env.example..."
    cp .env.example "${PACKAGE_DIR}/.env.example"

    # Note: Database schema is managed by Alembic migrations on backend startup
    # No init_db.sql needed in the package

    # Copy nginx config
    print_info "Copying nginx configuration..."
    cp frontend/nginx.conf "${PACKAGE_DIR}/config/"

    # Copy common scripts
    print_info "Copying utility scripts..."
    # The package keeps the repo's layout under scripts/: fix-model-permissions.sh sources
    # ../lib/common.sh from its own folder, and the installer copies scripts/ as is.
    mkdir -p "${PACKAGE_DIR}/scripts/lib" "${PACKAGE_DIR}/scripts/ops"
    cp scripts/lib/common.sh "${PACKAGE_DIR}/scripts/lib/"
    cp scripts/lib/pg-restore.sh "${PACKAGE_DIR}/scripts/lib/"
    cp scripts/lib/stack-health.sh "${PACKAGE_DIR}/scripts/lib/"
    cp scripts/lib/voiceprint-backup.sh "${PACKAGE_DIR}/scripts/lib/"
    cp scripts/lib/backup.sh "${PACKAGE_DIR}/scripts/lib/"
    cp scripts/lib/log.sh "${PACKAGE_DIR}/scripts/lib/"
    cp scripts/lib/host.sh "${PACKAGE_DIR}/scripts/lib/"
    cp scripts/lib/secrets.sh "${PACKAGE_DIR}/scripts/lib/"
    cp scripts/lib/streaming-optin.sh "${PACKAGE_DIR}/scripts/lib/"
    cp scripts/lib/search-tokenizer.sh "${PACKAGE_DIR}/scripts/lib/"
    # The installer tells the operator to run this when it cannot chown the models folder.
    cp scripts/ops/fix-model-permissions.sh "${PACKAGE_DIR}/scripts/ops/"
    write_layout_migration "${PACKAGE_DIR}/scripts/layout-migration.sh"

    print_success "Configuration files copied"
}

# The package ships no opentranscribe.sh, so its installer sources the manager's layout-migration block
# from this file: written here from the one copy in opentranscribe.sh, never kept as a second copy.
write_layout_migration() {
    sed -n '/^# --- BEGIN layout-migration ---$/,/^# --- END layout-migration ---$/p' opentranscribe.sh >"$1"
    if ! grep -q '^migrate_install_layout()' "$1"; then
        print_error "opentranscribe.sh has no layout-migration block to package"
        exit 1
    fi
}

#######################
# INSTALLATION SCRIPTS
#######################

copy_installation_scripts() {
    print_header "Copying Installation Scripts"

    # Copy installation script
    print_info "Copying install.sh..."
    cp scripts/ops/install-offline-package.sh "${PACKAGE_DIR}/install.sh"
    chmod +x "${PACKAGE_DIR}/install.sh"

    # Copy uninstall script
    print_info "Copying uninstall.sh..."
    cp scripts/ops/uninstall-offline-package.sh "${PACKAGE_DIR}/uninstall.sh"
    chmod +x "${PACKAGE_DIR}/uninstall.sh"

    # Copy management wrapper
    print_info "Copying opentr-offline.sh..."
    cp scripts/ops/opentr-offline.sh "${PACKAGE_DIR}/opentr-offline.sh"
    chmod +x "${PACKAGE_DIR}/opentr-offline.sh"

    print_success "Installation scripts copied"
}

#######################
# DOCUMENTATION
#######################

copy_documentation() {
    print_header "Copying Documentation"

    print_info "Rendering the offline installation page as README.md..."
    # The docs page is the one source; the package carries it as its README without any front matter.
    awk 'NR == 1 && /^---$/ { fm = 1; next } fm && /^---$/ { fm = 0; next } !fm' \
        docs-site/docs/installation/offline-installation.md >"${PACKAGE_DIR}/README.md"

    print_success "Documentation copied"
}

#######################
# PACKAGE FINALIZATION
#######################

finalize_package() {
    print_header "Finalizing Package"

    # Create checksums
    create_checksums "$PACKAGE_DIR"

    # Create package info
    print_info "Creating package metadata..."
    cat >"${PACKAGE_DIR}/package-info.json" <<EOF
{
  "name": "OpenTranscribe Offline Package",
  "version": "${VERSION}",
  "created_at": "$(date -u +"%Y-%m-%dT%H:%M:%SZ")",
  "created_by": "$(whoami)@$(hostname)",
  "git_commit": "$(git rev-parse HEAD)",
  "git_branch": "$(git rev-parse --abbrev-ref HEAD)",
  "docker_images": ${#IMAGES[@]},
  "package_size_uncompressed": "$(get_dir_size "$PACKAGE_DIR")"
}
EOF

    print_success "Package finalized"
}

#######################
# COMPRESSION
#######################

prompt_compression() {
    print_header "Package Compression"

    local package_size
    package_size=$(get_dir_size "$PACKAGE_DIR")

    print_info "Package is ready to compress"
    print_info "Uncompressed package size: $package_size"
    print_info "Estimated compressed size: 15-20GB"
    echo
    print_warning "Compression will take 30-60 minutes using all CPU threads"
    print_info "You can skip compression if:"
    print_info "  - Testing the package locally"
    print_info "  - Using fast local network transfer"
    print_info "  - Planning to compress manually later"
    echo

    # Prompt user for compression
    while true; do
        read -p "Do you want to compress the package now? (y/n): " -r response
        case $response in
            [Yy]*)
                return 0 # Compress
                ;;
            [Nn]*)
                return 1 # Skip compression
                ;;
            *)
                echo "Please answer y (yes) or n (no)."
                ;;
        esac
    done
}

compress_package() {
    print_header "Compressing Package"

    local output_file="${BUILD_DIR}/${PACKAGE_NAME}.tar.xz"

    print_info "Compressing with multi-threaded xz..."
    print_info "This may take 30-60 minutes..."
    print_warning "Using all available CPU threads for maximum speed"

    cd "$BUILD_DIR"

    # Use xz with all threads (-T0) for maximum speed
    # -9 for maximum compression
    # -v for verbose output
    # --keep to keep the source directory
    tar -cf - "$PACKAGE_NAME" | xz -9 -T0 -v -c >"${PACKAGE_NAME}.tar.xz"

    cd - >/dev/null

    local compressed_size
    local uncompressed_size
    compressed_size=$(get_dir_size "$output_file")
    uncompressed_size=$(get_dir_size "$PACKAGE_DIR")

    print_success "Package compressed"
    print_info "Uncompressed size: $uncompressed_size"
    print_info "Compressed size: $compressed_size"
    print_info "Location: $output_file"

    # Create checksum for the compressed package
    print_info "Creating package checksum..."
    cd "$BUILD_DIR"
    sha256sum "${PACKAGE_NAME}.tar.xz" >"${PACKAGE_NAME}.tar.xz.sha256"
    cd - >/dev/null

    print_success "Package checksum created"
}

create_uncompressed_checksum() {
    print_header "Creating Package Checksum"

    print_info "Creating checksum for uncompressed package..."
    cd "$BUILD_DIR"

    # Create a checksum file listing all files in the package
    find "$PACKAGE_NAME" -type f -exec sha256sum {} \; >"${PACKAGE_NAME}.sha256"

    cd - >/dev/null

    print_success "Checksum file created: ${BUILD_DIR}/${PACKAGE_NAME}.sha256"
}

#######################
# MAIN
#######################

main() {
    print_header "OpenTranscribe Offline Package Builder v${VERSION}"

    print_info "This script will create a complete offline installation package"
    print_info "Package name: ${PACKAGE_NAME}"
    print_info "Estimated size: 15-20GB compressed, ~60GB uncompressed"
    print_warning "This process will take 1-2 hours and requires internet access"
    echo

    # Execute build steps
    preflight_checks
    require_streaming_models_choice
    extract_docker_images
    setup_directories
    pull_and_save_images
    download_models
    copy_configuration
    copy_installation_scripts
    copy_documentation
    finalize_package

    # Prompt for compression
    if prompt_compression; then
        # User chose to compress
        compress_package
        PACKAGE_COMPRESSED=true
    else
        # User chose to skip compression
        print_info "Skipping compression..."
        create_uncompressed_checksum
        PACKAGE_COMPRESSED=false
    fi

    # Final summary
    print_header "Build Complete!"

    echo -e "${GREEN}✅ Offline package created successfully!${NC}\n"

    echo -e "Build output structure:"
    echo -e "  ${CYAN}./offline-package-build/${NC}"
    echo -e "  └── ${CYAN}linux/${NC}     (Linux offline package)"
    echo -e "      └── ${YELLOW}opentranscribe-offline-v${VERSION}/${NC}\n"

    if [ "$PACKAGE_COMPRESSED" = true ]; then
        # Compressed package summary
        echo -e "Package location:"
        echo -e "  ${CYAN}${BUILD_DIR}/${PACKAGE_NAME}.tar.xz${NC}\n"
        echo -e "Package checksum:"
        echo -e "  ${CYAN}${BUILD_DIR}/${PACKAGE_NAME}.tar.xz.sha256${NC}\n"
        echo -e "Next steps:"
        echo -e "  1. Verify: ${YELLOW}cd ${BUILD_DIR} && sha256sum -c ${PACKAGE_NAME}.tar.xz.sha256${NC}"
        echo -e "  2. Transfer package to target system"
        echo -e "  3. Extract: ${YELLOW}tar -xf ${PACKAGE_NAME}.tar.xz${NC}"
        echo -e "  4. Install: ${YELLOW}cd ${PACKAGE_NAME} && sudo ./install.sh${NC}\n"
    else
        # Uncompressed package summary
        echo -e "Package location (uncompressed):"
        echo -e "  ${CYAN}${PACKAGE_DIR}/${NC}\n"
        echo -e "Package checksum:"
        echo -e "  ${CYAN}${BUILD_DIR}/${PACKAGE_NAME}.sha256${NC}\n"
        echo -e "Next steps:"
        echo -e "  ${YELLOW}Option 1: Transfer uncompressed${NC}"
        echo -e "    1. Copy entire directory to target system"
        echo -e "    2. Install: ${YELLOW}cd ${PACKAGE_NAME} && sudo ./install.sh${NC}\n"
        echo -e "  ${YELLOW}Option 2: Compress manually later${NC}"
        echo -e "    1. ${YELLOW}cd ${BUILD_DIR}${NC}"
        echo -e "    2. Compress: ${YELLOW}tar -cf - ${PACKAGE_NAME} | xz -9 -T0 > ${PACKAGE_NAME}.tar.xz${NC}"
        echo -e "    3. Checksum: ${YELLOW}sha256sum ${PACKAGE_NAME}.tar.xz > ${PACKAGE_NAME}.tar.xz.sha256${NC}"
        echo -e "    4. Transfer and extract as usual\n"
    fi

    print_success "🎉 Build process complete!"
}

# Run main function
main
