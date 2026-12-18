#!/bin/bash
set -e

# OpenTranscribe Windows Installer Builder
# Creates a complete Windows installer package for offline deployment
# Usage: ./scripts/build/build-windows-installer.sh [version] [--local]
#
# Options:
#   version    Package version (default: git short hash)
#   --local    Use locally built Docker images instead of pulling from Docker Hub
#
# This script runs on Linux and prepares all files needed for Inno Setup on Windows

# Source shared functions (colors, print helpers, model selection)
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/lib/offline-common.sh
source "${SCRIPT_DIR}/../lib/offline-common.sh"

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
PACKAGE_NAME="opentranscribe-windows-v${VERSION}"
BUILD_DIR="./offline-package-build/windows"
PACKAGE_DIR="${BUILD_DIR}/${PACKAGE_NAME}"

#######################
# PRE-FLIGHT CHECKS
#######################

preflight_checks() {
    print_header "Pre-flight Checks"

    # Check for required commands
    local missing_commands=()

    for cmd in docker git tar; do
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

    # Check for required source files
    local missing_files=()

    if [ ! -f ".env.example" ]; then
        missing_files+=(".env.example")
    fi

    if [ ! -f "deploy/windows-installer/README-WINDOWS.md" ]; then
        missing_files+=("deploy/windows-installer/README-WINDOWS.md")
    fi

    if [ ! -f "deploy/windows-installer/installer.iss" ]; then
        missing_files+=("deploy/windows-installer/installer.iss")
    fi

    # Required since the license placeholder branch was removed (issue #862): the
    # installer must convey the real AGPL text, so a missing one is a build failure
    # rather than a synthesized stand-in.
    if [ ! -f "LICENSE" ]; then
        missing_files+=("LICENSE")
    fi

    if [ ! -f "NOTICE" ]; then
        missing_files+=("NOTICE")
    fi

    if [ ${#missing_files[@]} -ne 0 ]; then
        print_error "Missing required files: ${missing_files[*]}"
        exit 1
    fi

    print_success "All required source files present"

    # Check disk space (need at least 80GB free)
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

extract_infrastructure_images() {
    local compose_file="docker-compose.yml"

    if [ ! -f "$compose_file" ]; then
        print_error "docker-compose.yml not found!"
        exit 1
    fi

    # Extract infrastructure service images (postgres, redis, minio, opensearch)
    grep -E "^\s*image:\s*" "$compose_file" |
        sed -E 's/^\s*image:\s*//; s/\s*$//' |
        grep -v "^#" |
        sort -u
}

extract_docker_images() {
    print_header "Extracting Docker Images from Configuration"

    print_info "Source: docker-compose.yml (single source of truth)"

    # Get infrastructure images from main docker-compose.yml
    mapfile -t INFRASTRUCTURE_IMAGES < <(extract_infrastructure_images)

    # Add production application images
    #
    # OT_IMAGE_TAG (issue #781/N7), unset defaults to "latest" — today's behaviour, unchanged.
    # Same fix as build-offline-package.sh's twin: without it, a developer packaging v0.5.0
    # after v0.6.0 has shipped has no way to pin which version gets pulled/saved here.
    #
    # ⚠️ Unlike the Linux packager, copy_configuration() below does not re-sync image tags in
    # the copied deploy/compose/docker-compose.offline.yml (it has no such loop even for infrastructure
    # images today). So setting OT_IMAGE_TAG for a Windows build pins what gets pulled/saved,
    # but the packaged compose file still asks for `:latest` until that sync is added — a
    # narrower version of the exact bug this fixes on Linux. Left as a known gap rather than
    # silently "fixed" here: extending copy_configuration was out of this change's scope
    # (issue #781 is the SBOM/checksum gate; N7 is one adjacent fix, not a Windows packaging
    # overhaul), and the default (OT_IMAGE_TAG unset) is unaffected either way.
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
    # The engine's verified model sets; copied in download_models() from the build machine.
    mkdir -p "${PACKAGE_DIR}/models/engine"
    mkdir -p "${PACKAGE_DIR}/config"
    mkdir -p "${PACKAGE_DIR}/database"
    mkdir -p "${PACKAGE_DIR}/scripts"

    print_success "Directory structure created"
}

# pull_and_save_images() is provided by offline-common.sh

# pull_and_save_images() is provided by offline-common.sh

download_models() {
    print_header "Provisioning AI Models"

    # One provisioning path for every install: scripts/ops/download-models.sh pulls, converts, exports
    # and verifies the engine's pinned model sets (`ot-engine models ...`, in the engine image)
    # and fetches the NLTK corpora. It runs against the build machine's own model cache and is
    # idempotent, so a cache provisioned earlier is only re-verified. No Hugging Face token is
    # needed: every set is ungated.
    local model_cache="${MODEL_CACHE_DIR:-./models}"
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

    if [ -d "${model_cache}/nltk_data" ] && [ "$(ls -A "${model_cache}/nltk_data" 2>/dev/null)" ]; then
        cp -R "${model_cache}/nltk_data"/. "${PACKAGE_DIR}/models/nltk_data/"
        print_info "  Copied NLTK data files"
    else
        print_warning "No NLTK data found to copy"
    fi

    local model_size
    model_size=$(get_dir_size "${PACKAGE_DIR}/models")
    print_success "Models provisioned and packaged ($model_size)"
}

#######################
# CONFIGURATION FILES
#######################

copy_configuration() {
    print_header "Copying Configuration Files"

    # Copy docker-compose for Windows (base + offline overlay + gpu-scale)
    print_info "Copying docker-compose configuration..."
    cp docker-compose.yml "${PACKAGE_DIR}/config/docker-compose.yml"
    cp deploy/compose/docker-compose.offline.yml "${PACKAGE_DIR}/config/docker-compose.offline.yml"

    # Copy gpu-scale.yml for multi-GPU Windows systems
    print_info "Copying deploy/compose/docker-compose.gpu-scale.yml (multi-GPU scaling)..."
    cp deploy/compose/docker-compose.gpu-scale.yml "${PACKAGE_DIR}/config/docker-compose.gpu-scale.yml"

    # The engine's GPU reservation; run_opentranscribe.bat adds it on an NVIDIA host.
    print_info "Copying deploy/compose/docker-compose.engine-gpu.yml (engine GPU reservation)..."
    cp deploy/compose/docker-compose.engine-gpu.yml "${PACKAGE_DIR}/config/docker-compose.engine-gpu.yml"

    # Ship .env with placeholders intact - secrets are generated ON THE USER'S
    # MACHINE at first run (generate-secrets.ps1, invoked by run_opentranscribe.bat).
    # Baking secrets in at build time would give every installation of this
    # package identical passwords and encryption keys.
    print_info "Creating .env (credentials generated at first run on the target machine)..."
    cp .env.example "${PACKAGE_DIR}/.env"

    # Configure for offline/air-gapped deployment
    print_info "Configuring offline mode settings..."

    # Enable offline mode for HuggingFace. .env.example ships the key ACTIVE (HF_HUB_OFFLINE=0), so
    # the pattern must match it with or without a leading `#`.
    sed -i "s|^#\?[[:space:]]*HF_HUB_OFFLINE=.*|HF_HUB_OFFLINE=1|g" "${PACKAGE_DIR}/.env"

    # Note: Windows paths use forward slashes in Docker volume mounts even on Windows
    # Docker Desktop on Windows handles the path translation automatically
    # The installer will be at C:\Program Files\OpenTranscribe, but Docker sees it as /host_mnt/c/...
    # We keep relative paths which work correctly with Docker Desktop's automatic path mounting

    print_success "Offline mode configured for Windows installer"
    print_info "✓ Offline mode enabled (HF_HUB_OFFLINE=1) - AI models pre-installed"
    print_info "✓ HUGGINGFACE_TOKEN not required for offline operation"
    print_info "✓ Unique credentials will be generated per-install at first run"

    # Also copy .env.example as template for reference
    print_info "Copying .env.example as template..."
    cp .env.example "${PACKAGE_DIR}/config/.env.example"

    # Note: Database schema is managed by Alembic migrations on backend startup
    # No init_db.sql needed in the package

    # Copy nginx config if it exists
    if [ -f "frontend/nginx.conf" ]; then
        print_info "Copying nginx configuration..."
        cp frontend/nginx.conf "${PACKAGE_DIR}/config/"
    fi

    print_success "Configuration files copied"
}

#######################
# WINDOWS INSTALLER FILES
#######################

copy_windows_installer_files() {
    print_header "Copying Windows Installer Files"

    # Copy existing installer files from deploy/windows-installer
    print_info "Copying Inno Setup script..."
    cp deploy/windows-installer/installer.iss "${PACKAGE_DIR}/"

    print_info "Copying batch scripts..."
    cp deploy/windows-installer/run_opentranscribe.bat "${PACKAGE_DIR}/"
    cp deploy/windows-installer/uninstall_opentranscribe.bat "${PACKAGE_DIR}/"

    print_info "Copying installer assets..."
    cp deploy/windows-installer/ot-icon.ico "${PACKAGE_DIR}/"

    # Legal files, verbatim from the repo root (issue #862).
    #
    # This used to copy windows-installer/license.txt — a 61-line SUMMARY of the AGPL with
    # a hand-maintained third-party list and a repository URL that had been renamed away —
    # and, when that file was empty, SYNTHESIZED an even shorter placeholder saying "see
    # the LICENSE file in the main repository". A placeholder that points somewhere else
    # is the opposite of the requirement: GPL-family licences must ACCOMPANY the copy you
    # convey. There is no fallback branch now, deliberately; a missing LICENSE fails the
    # build rather than shipping an installer that conveys no licence.
    print_info "Copying LICENSE and NOTICE..."
    cp LICENSE "${PACKAGE_DIR}/LICENSE.txt"
    cp NOTICE "${PACKAGE_DIR}/NOTICE.txt"

    cp deploy/windows-installer/preinstall.txt "${PACKAGE_DIR}/"
    cp deploy/windows-installer/after-install.txt "${PACKAGE_DIR}/"

    # Copy prerequisite checker script
    if [ -f "deploy/windows-installer/check-prerequisites.ps1" ]; then
        print_info "Copying prerequisite checker..."
        cp deploy/windows-installer/check-prerequisites.ps1 "${PACKAGE_DIR}/"
    fi

    # Copy first-run secret generator (required - secrets are not baked into the package)
    print_info "Copying first-run secret generator..."
    cp deploy/windows-installer/generate-secrets.ps1 "${PACKAGE_DIR}/"

    # Copy Windows-specific README
    print_info "Copying Windows README..."
    cp deploy/windows-installer/README-WINDOWS.md "${PACKAGE_DIR}/"

    print_success "Windows installer files copied"
}

#######################
# PACKAGE FINALIZATION
#######################

finalize_package() {
    print_header "Finalizing Package"

    # Create checksums for Docker images (important for integrity verification)
    print_info "Creating Docker image checksums..."
    cd "${PACKAGE_DIR}/docker-images"
    for tar_file in *.tar; do
        if [ -f "$tar_file" ]; then
            sha256sum "$tar_file" >>checksums.sha256
            print_info "  Checksum created for $tar_file"
        fi
    done
    cd - >/dev/null

    # Create package info
    print_info "Creating package metadata..."
    cat >"${PACKAGE_DIR}/package-info.json" <<EOF
{
  "name": "OpenTranscribe Windows Installer Package",
  "version": "${VERSION}",
  "created_at": "$(date -u +"%Y-%m-%dT%H:%M:%SZ")",
  "created_by": "$(whoami)@$(hostname)",
  "git_commit": "$(git rev-parse HEAD)",
  "git_branch": "$(git rev-parse --abbrev-ref HEAD)",
  "docker_images": ${#IMAGES[@]},
  "package_size_uncompressed": "$(get_dir_size "$PACKAGE_DIR")",
  "target_platform": "Windows 10/11 with Docker Desktop"
}
EOF

    # Create checksums for entire package
    create_checksums "$PACKAGE_DIR"

    print_success "Package finalized"
}

#######################
# MAIN
#######################

main() {
    print_header "OpenTranscribe Windows Installer Builder v${VERSION}"

    print_info "This script will create a Windows installer package"
    print_info "Package name: ${PACKAGE_NAME}"
    print_info "Estimated size: ~60GB uncompressed"
    print_warning "This process will take 1-2 hours and requires internet access"
    echo

    # Execute build steps
    preflight_checks
    extract_docker_images
    setup_directories
    pull_and_save_images
    download_models
    copy_configuration
    copy_windows_installer_files
    finalize_package

    # Final summary
    print_header "Build Complete!"

    echo -e "${GREEN}✅ Windows installer package created successfully!${NC}\n"

    echo -e "Package location:"
    echo -e "  ${CYAN}${PACKAGE_DIR}/${NC}\n"

    echo -e "Next steps:"
    echo -e "  1. Transfer the entire folder to a Windows machine"
    echo -e "  2. Install Inno Setup on Windows: ${YELLOW}https://jrsoftware.org/isdl.php${NC}"
    echo -e "  3. Open ${YELLOW}installer.iss${NC} in Inno Setup Compiler"
    echo -e "  4. Update the BuildDir path in installer.iss to match your Windows location"
    echo -e "  5. Click Build → Compile to create the installer executable"
    echo -e "  6. Run the generated .exe to install OpenTranscribe\n"

    echo -e "Package contents:"
    echo -e "  - Docker images: ${#IMAGES[@]} images"
    echo -e "  - AI models: the engine's verified model sets and the NLTK corpora"
    echo -e "  - Configuration files and database schema"
    echo -e "  - Inno Setup script and batch files"
    echo -e "  - Complete documentation\n"

    print_success "🎉 Build process complete!"
}

# Run main function
main
