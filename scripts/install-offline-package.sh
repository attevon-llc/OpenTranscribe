#!/bin/bash
set -euo pipefail

# OpenTranscribe Offline Installation Script
# Installs OpenTranscribe on air-gapped systems
# Usage: sudo ./install.sh

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
CYAN='\033[0;36m'
NC='\033[0m' # No Color

# Configuration
INSTALL_DIR="/opt/opentranscribe"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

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

# Check if running as root
check_root() {
    if [ "$EUID" -ne 0 ]; then
        print_error "This script must be run as root (use sudo)"
        exit 1
    fi
}

#######################
# SYSTEM VALIDATION
#######################

validate_system() {
    print_header "System Validation"

    # Check OS
    if [ -f /etc/os-release ]; then
        # shellcheck source=/dev/null  # Runtime file, not available during static analysis
        . /etc/os-release
        # shellcheck disable=SC2153  # NAME and VERSION are set by /etc/os-release
        print_info "Operating System: ${NAME:-unknown} ${VERSION:-}"

        if [[ ! "${ID:-}" =~ ^(ubuntu|debian)$ ]]; then
            print_warning "This script is designed for Ubuntu/Debian"
            print_warning "You are running: ${NAME:-unknown}"
            read -p "Continue anyway? (y/N) " -n 1 -r
            echo
            if [[ ! $REPLY =~ ^[Yy]$ ]]; then
                exit 1
            fi
        fi
    else
        print_warning "Cannot detect OS version"
    fi

    # Check Docker
    if ! command_exists docker; then
        print_error "Docker is not installed"
        print_info "Please install Docker before running this installer"
        print_info "Visit: https://docs.docker.com/engine/install/"
        exit 1
    fi

    local docker_version
    docker_version=$(docker --version | cut -d' ' -f3 | cut -d',' -f1)
    print_success "Docker installed: $docker_version"

    # Check if Docker is running
    if ! docker info >/dev/null 2>&1; then
        print_error "Docker daemon is not running"
        print_info "Start Docker with: sudo systemctl start docker"
        exit 1
    fi

    print_success "Docker daemon is running"

    # Check for NVIDIA GPU
    if command_exists nvidia-smi; then
        print_info "Checking NVIDIA GPU..."
        if nvidia-smi >/dev/null 2>&1; then
            # Captured whole, then trimmed to the first line — NOT `nvidia-smi ... | head -1`.
            # This script runs under `set -euo pipefail` and nvidia-smi prints ONE LINE PER
            # GPU, so on any multi-GPU host `head -1` exits after the first, nvidia-smi takes
            # SIGPIPE (141), `pipefail` makes that the pipeline's status, and the ASSIGNMENT
            # aborts the OFFLINE INSTALLER — at the GPU-detection step, on exactly the hosts
            # this branch exists to serve. Same `grep -c` reasoning as the toolkit check below,
            # applied to an early-exiting `head` rather than an early-exiting `grep`.
            local gpu_info
            gpu_info=$(nvidia-smi --query-gpu=name --format=csv,noheader)
            gpu_info="${gpu_info%%$'\n'*}"
            print_success "GPU detected: $gpu_info"

            # Check NVIDIA Container Toolkit (check for package, not by running container)
            #
            # `grep -c ... -gt 0`, never `| grep -q`. This script runs under `set -o pipefail`,
            # and `grep -q` exits at its FIRST match, killing the producer with SIGPIPE — so the
            # pipeline reports failure exactly when the package WAS found. Measured on this host:
            # `dpkg -l` is 447 KB, ~7x the 64 KB pipe buffer, so the producer is still writing
            # when grep leaves; `rpm -qa` is the same order on an RPM host. Written the old way,
            # an installed toolkit is reported as missing and the installer tells the operator
            # OpenTranscribe "will fall back to CPU mode" on a perfectly good GPU host.
            # `grep -c` reads the whole stream, so there is no early exit to race.
            local toolkit_version
            if [ "$(dpkg -l 2>/dev/null | grep -c nvidia-container-toolkit)" -gt 0 ]; then
                # ...and the same again for the version read: a Debian host normally carries
                # BOTH `nvidia-container-toolkit` and `nvidia-container-toolkit-base`, so awk
                # emits two lines and `head -1` leaves it with SIGPIPE. Trim in-shell instead.
                toolkit_version=$(dpkg -l 2>/dev/null | grep nvidia-container-toolkit | awk '{print $3}')
                toolkit_version="${toolkit_version%%$'\n'*}"
                print_success "NVIDIA Container Toolkit installed: $toolkit_version"
            elif [ "$(rpm -qa 2>/dev/null | grep -c nvidia-container-toolkit)" -gt 0 ]; then
                # Same again on the RPM side: `nvidia-container-toolkit` and
                # `nvidia-container-toolkit-base` both match, so `head -1` would SIGPIPE grep.
                toolkit_version=$(rpm -qa 2>/dev/null | grep nvidia-container-toolkit)
                toolkit_version="${toolkit_version%%$'\n'*}"
                print_success "NVIDIA Container Toolkit installed: $toolkit_version"
            else
                print_warning "NVIDIA GPU detected but Container Toolkit not installed"
                print_warning "Install it from: https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/install-guide.html"
                print_warning "OpenTranscribe will fall back to CPU mode"
            fi
        else
            print_warning "nvidia-smi command failed"
        fi
    else
        print_info "No NVIDIA GPU detected - will use CPU mode"
    fi

    # Check disk space (need at least 80GB)
    local available_space
    available_space=$(df -BG /opt 2>/dev/null | tail -1 | awk '{print $4}' | sed 's/G//')
    if [ -z "$available_space" ]; then
        available_space=$(df -BG / 2>/dev/null | tail -1 | awk '{print $4}' | sed 's/G//')
    fi

    if [ -n "$available_space" ] && [ "$available_space" -lt 80 ]; then
        print_error "Insufficient disk space"
        print_error "Required: 80GB, Available: ${available_space}GB"
        exit 1
    fi

    print_success "Sufficient disk space available: ${available_space}GB"

    # Check Docker Compose
    if docker compose version >/dev/null 2>&1; then
        local compose_version
        compose_version=$(docker compose version --short)
        print_success "Docker Compose installed: $compose_version"
    else
        print_error "Docker Compose not available"
        print_info "Please install Docker Compose v2"
        exit 1
    fi

    print_success "System validation passed"
}

#######################
# INSTALL LAYOUT
#######################

# --- BEGIN layout-migration ---
# Moves an install to this release's layout once, with a backup first (docs/design/repo-hardening,
# README "What the 0.7.0 manager does"). The offline package ships no opentranscribe.sh, so
# scripts/install-offline-package.sh holds this block verbatim;
# backend/tests/unit/tooling/test_manager_layout_migration.py fails when the copies differ.

# Every root overlay a 0.5.x or 0.6.x release shipped: release-manifest.txt at v0.5.0, v0.5.1,
# v0.6.0 and v0.6.1, and the offline installer of those tags. Fixed here rather than read from the
# installed manifest, which a 0.6.x update-full may already have replaced with the new one.
OT_LAYOUT_LEGACY_OVERLAYS=(
    docker-compose.backup.yml docker-compose.blackwell.yml docker-compose.db-roles.yml
    docker-compose.diar-native-gpu.yml docker-compose.diar-native.yml docker-compose.gpu-scale.yml
    docker-compose.gpu-split.yml docker-compose.gpu.yml docker-compose.lite.yml
    docker-compose.nginx.yml docker-compose.offline.yml docker-compose.prod.yml
    docker-compose.scratch-tmpfs.yml
)

# The base file uses `env_file` with `required`, which Compose reads from 2.24.0 on (contract C17).
OT_COMPOSE_MIN_VERSION="2.24.0"

# Return 1, with the remedy, when Docker Compose is missing or older than the floor. Runs before
# anything is stopped, moved or downloaded.
ot_compose_version_ok() {
    local have
    have=$(docker compose version --short 2>/dev/null || true)
    have="${have#v}"
    have="${have%%[-+]*}"
    case "$have" in [0-9]*.[0-9]*) ;; *) have="" ;; esac
    if [ -n "$have" ] && [ "$(printf '%s\n%s\n' "$OT_COMPOSE_MIN_VERSION" "$have" | sort -V | sed -n 1p)" = "$OT_COMPOSE_MIN_VERSION" ]; then
        return 0
    fi
    echo -e "${RED}❌ Docker Compose ${have:-(not found)} is older than ${OT_COMPOSE_MIN_VERSION}, which this release needs.${NC}" >&2
    echo -e "${YELLOW}   Nothing was changed. Update Docker Compose, then run this command again.${NC}" >&2
    return 1
}

# Print the paths manifest $1 lists, one per line; with $2 = skip-preserve, without its `preserve`
# entries (user-owned files). A missing manifest lists nothing.
ot_manifest_paths() {
    local line path flags
    [ -f "$1" ] || return 0
    while IFS= read -r line || [ -n "$line" ]; do
        case "$line" in '' | '#'*) continue ;; esac
        path=$(printf '%s' "$line" | cut -f1 | tr -d '[:space:]')
        flags=$(printf '%s' "$line" | cut -s -f2)
        [ -n "$path" ] || continue
        if [ "${2:-}" = skip-preserve ]; then
            case ",$flags," in *,preserve,*) continue ;; esac
        fi
        printf '%s\n' "$path"
    done <"$1"
}

# Whether $1 may be archived: a regular file inside the install, and none of the paths every
# release keeps (C1, C4) or the user owns (.env, certificates, secrets, models, backups; C9, C10).
ot_layout_path_movable() {
    case "$1" in
        '' | /* | .. | ../* | */.. | */../*) return 1 ;;
        .env | .env.* | docker-compose.yml | opentranscribe.sh | release-manifest.txt | setup-opentranscribe.sh) return 1 ;;
        backups/* | secrets/* | models/* | nginx/ssl/* | logs/*) return 1 ;;
    esac
    [ -f "$1" ]
}

# Print the paths to archive: a fixed legacy overlay, or a non-`preserve` entry of the previous
# manifest $2, that the list $1 of what this release ships does not name. Without $1 nothing is
# stale: an install that cannot say what it ships keeps every file.
ot_layout_stale_paths() {
    local current="$1" previous="${2:-}" listed path
    [ -f "$current" ] || return 0
    listed=$(ot_manifest_paths "$current")
    {
        printf '%s\n' "${OT_LAYOUT_LEGACY_OVERLAYS[@]}"
        if [ -n "$previous" ]; then ot_manifest_paths "$previous" skip-preserve; fi
    } | sort -u | while IFS= read -r path; do
        if grep -Fqx -- "$path" <<<"$listed"; then continue; fi
        if ot_layout_path_movable "$path"; then printf '%s\n' "$path"; fi
    done
}

# Archive what this release no longer ships: copy it and .env to backups/layout-<UTC time>/, stop
# the stack with the function named by $3, then move it there. $1 lists what this release ships
# (manifest format); $2 is the manifest the update replaced, or empty, and is consumed. `.env` is
# copied, never edited. A second run finds nothing stale and changes nothing.
migrate_install_layout() {
    local current="$1" previous="${2:-}" stop_stack="$3" stale backup path
    ot_compose_version_ok || return 1
    stale=$(ot_layout_stale_paths "$current" "$previous")
    if [ -z "$stale" ]; then
        if [ -n "$previous" ]; then rm -f "$previous"; fi
        return 0
    fi
    backup="backups/layout-$(date -u +%Y%m%dT%H%M%SZ)"
    echo -e "${YELLOW}📦 Moving files this release no longer ships to ${backup}/:${NC}"
    (umask 077 && mkdir -p "$backup") || return 1
    if [ -f .env ]; then cp -p .env "$backup/.env" || return 1; fi
    while IFS= read -r path; do
        echo "  • $path"
        mkdir -p "$backup/$(dirname "$path")" || return 1
        cp -p "$path" "$backup/$path" || return 1
    done <<<"$stale"
    if ! "$stop_stack"; then
        echo -e "${RED}❌ Could not stop the stack; nothing was moved (copies are in ${backup}/).${NC}"
        return 1
    fi
    while IFS= read -r path; do
        mv -f "$path" "$backup/$path" || return 1
    done <<<"$stale"
    if [ -n "$previous" ] && [ -f "$previous" ]; then mv -f "$previous" "$backup/release-manifest.txt"; fi
    echo -e "${GREEN}✓ Install layout updated; volumes and .env untouched${NC}"
}
# --- END layout-migration ---

# migrate_install_layout's stop step for an offline install: the chain opentr.sh starts it with.
# `down --remove-orphans`, never `-v`: named volumes are the user's data.
offline_stop_stack() {
    local -a chain=(-f docker-compose.yml)
    if [ -f docker-compose.offline.yml ]; then chain+=(-f docker-compose.offline.yml); fi
    docker compose "${chain[@]}" down --remove-orphans
}

# Before anything is installed: the Compose floor, and on a re-install over an older offline
# install, the root overlays this package no longer installs go to backups/layout-<UTC time>/.
# Same step as opentranscribe.sh's update-full, start and restart.
migrate_existing_install() {
    local shipped file rc=0
    if [ ! -f "$INSTALL_DIR/docker-compose.yml" ]; then
        ot_compose_version_ok
        return
    fi
    shipped=$(mktemp)
    for file in "$SCRIPT_DIR"/config/docker-compose*.yml; do
        if [ -f "$file" ]; then basename "$file" >>"$shipped"; fi
    done
    (cd "$INSTALL_DIR" && migrate_install_layout "$shipped" "" offline_stop_stack) || rc=$?
    rm -f "$shipped"
    return "$rc"
}

#######################
# PACKAGE VERIFICATION
#######################

verify_package() {
    print_header "Verifying Package Integrity"

    # Check for checksums file
    if [ ! -f "$SCRIPT_DIR/checksums.sha256" ]; then
        print_warning "Checksum file not found - skipping verification"
        return
    fi

    print_info "Verifying package checksums..."

    cd "$SCRIPT_DIR"

    # Run checksum verification with detailed output
    local checksum_output
    checksum_output=$(sha256sum -c checksums.sha256 2>&1)
    local checksum_result=$?

    if [ $checksum_result -eq 0 ]; then
        print_success "Package integrity verified"
    else
        print_error "Package integrity check failed"
        print_error "Details:"
        echo "$checksum_output" | while read -r line; do
            if [[ "$line" =~ FAILED ]]; then
                print_error "  $line"
            fi
        done
        print_error "Package may be corrupted or tampered with"

        # Show which files failed
        echo
        print_info "Failed checksums:"
        echo "$checksum_output" | grep FAILED

        exit 1
    fi
    cd - >/dev/null
}

#######################
# DOCKER IMAGES
#######################

load_docker_images() {
    print_header "Loading Docker Images"

    local image_dir="$SCRIPT_DIR/docker-images"

    if [ ! -d "$image_dir" ]; then
        print_error "Docker images directory not found: $image_dir"
        exit 1
    fi

    local images=("$image_dir"/*.tar)
    local total=${#images[@]}
    local current=0

    print_info "Found $total Docker images to load"
    print_warning "This may take 15-30 minutes..."
    echo

    for image_file in "${images[@]}"; do
        current=$((current + 1))
        local image_name
        image_name=$(basename "$image_file" .tar | tr '__' ':')

        echo -ne "${BLUE}[INFO]${NC} [$current/$total] Loading: $image_name"

        if docker load -i "$image_file" >/dev/null 2>&1; then
            echo -e "\r${GREEN}[SUCCESS]${NC} [$current/$total] Loaded: $image_name        "
        else
            echo -e "\r${RED}[ERROR]${NC} [$current/$total] Failed: $image_name        "
            print_error "Failed to load $image_file"
            exit 1
        fi
    done

    echo
    print_success "All Docker images loaded successfully"

    # Show loaded images
    print_info "Loaded images:"
    docker images --format "  {{.Repository}}:{{.Tag}}" | grep -E "(opentranscribe|postgres|redis|minio|opensearch)" || true
}

#######################
# INSTALLATION
#######################

install_files() {
    print_header "Installing OpenTranscribe"

    # Create installation directory
    print_info "Creating installation directory: $INSTALL_DIR"
    mkdir -p "$INSTALL_DIR"
    mkdir -p "$INSTALL_DIR/models"
    mkdir -p "$INSTALL_DIR/config"
    mkdir -p "$INSTALL_DIR/database"
    mkdir -p "$INSTALL_DIR/scripts"
    mkdir -p "$INSTALL_DIR/temp"

    # Copy Docker Compose configuration (base + offline override pattern + gpu-scale)
    print_info "Copying configuration files..."
    cp "$SCRIPT_DIR/config/docker-compose.yml" "$INSTALL_DIR/docker-compose.yml"
    cp "$SCRIPT_DIR/config/docker-compose.offline.yml" "$INSTALL_DIR/docker-compose.offline.yml"

    # Copy gpu-scale.yml if it exists (for multi-GPU systems)
    if [ -f "$SCRIPT_DIR/config/docker-compose.gpu-scale.yml" ]; then
        cp "$SCRIPT_DIR/config/docker-compose.gpu-scale.yml" "$INSTALL_DIR/docker-compose.gpu-scale.yml"
        print_info "  Copied docker-compose.gpu-scale.yml (multi-GPU support)"
    fi

    # The engine's GPU reservation. docker-compose.yml already carries the engine service;
    # opentr.sh loads this file next to the GPU overlay on a host with nvidia-smi.
    if [ -f "$SCRIPT_DIR/config/docker-compose.engine-gpu.yml" ]; then
        cp "$SCRIPT_DIR/config/docker-compose.engine-gpu.yml" "$INSTALL_DIR/docker-compose.engine-gpu.yml"
        print_info "  Copied docker-compose.engine-gpu.yml (engine GPU reservation)"
    fi

    # The engine's internal secret FILE (compose secret ot_engine_internal_secret): 32 random
    # bytes as hex, mode 0600, created once, never printed. `docker compose up` fails without it.
    mkdir -p "$INSTALL_DIR/secrets"
    if [ ! -s "$INSTALL_DIR/secrets/ot_engine_internal_secret" ]; then
        (
            umask 077
            head -c 32 /dev/urandom | od -An -v -tx1 | tr -d ' \n' >"$INSTALL_DIR/secrets/ot_engine_internal_secret"
        )
        chmod 600 "$INSTALL_DIR/secrets/ot_engine_internal_secret"
    fi

    cp "$SCRIPT_DIR/config/nginx.conf" "$INSTALL_DIR/config/"

    # Copy scripts
    if [ -d "$SCRIPT_DIR/scripts" ]; then
        cp -r "$SCRIPT_DIR/scripts"/* "$INSTALL_DIR/scripts/" || true
    fi

    # Copy management wrapper
    cp "$SCRIPT_DIR/opentr-offline.sh" "$INSTALL_DIR/opentr.sh"
    chmod +x "$INSTALL_DIR/opentr.sh"

    # Copy uninstall script
    cp "$SCRIPT_DIR/uninstall.sh" "$INSTALL_DIR/uninstall.sh"
    chmod +x "$INSTALL_DIR/uninstall.sh"

    print_success "Files installed"
}

# A set the package bundles under its own licence (a manifest entry with an [acceptance] table,
# plan D15) is not loadable until THIS host's operator accepted the licence: the package builder's
# acceptance is never carried over (build-offline-package.sh drops models/engine/licences/). The
# engine image shows the licence from the bundled file, so this needs no network. On a terminal
# the operator types `accept`; unattended, only OT_ACCEPT_LICENCES=<licence id>@<12 hex> counts.
accept_engine_licences() {
    local image="${OT_ENGINE_IMAGE:-}" name token state tty=() flag=()
    if [ -z "$image" ]; then
        # The first local engine image. Read from a process substitution, not `| grep | head`:
        # under pipefail a reader that leaves early can SIGPIPE its producer (see scripts/CLAUDE.md).
        local candidate
        while IFS= read -r candidate; do
            case "$candidate" in
                *opentranscribe-engine:*)
                    image="$candidate"
                    break
                    ;;
            esac
        done < <(docker images --format '{{.Repository}}:{{.Tag}}')
    fi
    [ -n "$image" ] || return 0
    local run=(docker run --rm -u "${CONTAINER_UID_GID:-1000:999}" -v "$(realpath "$INSTALL_DIR/models/engine"):/models/engine"
        -e "OT_OPERATOR=$(id -un)" -e "OT_OPERATOR_HOST=$(hostname)")
    [ -t 0 ] && [ -t 1 ] && tty=(-it)
    while IFS=$'\t' read -r name token state present; do
        [ "$state" = pending ] && [ "$present" = present ] || continue
        flag=()
        [[ ",${OT_ACCEPT_LICENCES:-}," == *",$token,"* ]] && flag=(--accept-licence "$token")
        if "${run[@]}" ${tty[@]+"${tty[@]}"} "$image" models accept --set "$name" --method setup-script \
            ${flag[@]+"${flag[@]}"}; then
            print_info "Recorded the licence acceptance for engine set $name"
        else
            print_warning "Engine set $name stays unavailable: its licence was not accepted."
            print_warning "Accept later: docker run --rm -it -v <install dir>/models/engine:/models/engine $image models accept --set $name"
        fi
    done < <("${run[@]}" "$image" models list --gated)
}

install_models() {
    print_header "Installing AI Models"

    local model_dir="$SCRIPT_DIR/models"

    if [ ! -d "$model_dir" ]; then
        print_warning "Models directory not found - skipping"
        print_info "You will need to download models on first use"
        return
    fi

    print_info "Copying AI models to $INSTALL_DIR/models"
    print_warning "This may take 10-20 minutes (copying ~38GB)..."

    # Create model cache directories with proper structure
    mkdir -p "$INSTALL_DIR/models/huggingface"
    mkdir -p "$INSTALL_DIR/models/nltk_data"
    mkdir -p "$INSTALL_DIR/models/password-blocklist"
    mkdir -p "$INSTALL_DIR/models/engine"

    # Copy models
    if [ -d "$model_dir/huggingface" ]; then
        print_info "Copying HuggingFace models..."
        cp -r "$model_dir/huggingface" "$INSTALL_DIR/models/"
    fi

    if [ -d "$model_dir/nltk_data" ]; then
        print_info "Copying NLTK data..."
        cp -r "$model_dir/nltk_data" "$INSTALL_DIR/models/"
    fi

    # The engine's verified model sets. An air-gapped engine without them never becomes ready.
    if [ -s "$model_dir/engine/engine-provision.json" ]; then
        print_info "Copying verified engine models..."
        cp -r "$model_dir/engine"/. "$INSTALL_DIR/models/engine/"
    else
        print_warning "This package carries no verified engine models (models/engine/engine-provision.json)."
        print_warning "The engine will NOT become ready and no media can be processed until they are added."
    fi

    accept_engine_licences

    if [ -d "$model_dir/password-blocklist" ]; then
        print_info "Copying breached-password list..."
        cp -r "$model_dir/password-blocklist" "$INSTALL_DIR/models/"
    fi

    # Copy model manifest if exists
    if [ -f "$model_dir/model_manifest.json" ]; then
        cp "$model_dir/model_manifest.json" "$INSTALL_DIR/models/"
    fi

    # Set proper permissions for non-root container user (UID 1000)
    print_info "Setting model cache permissions for container compatibility..."
    # appuser is uid 1000 / gid 999 in the backend image (issue #580).
    chown -R 1000:999 "$INSTALL_DIR/models" 2>/dev/null || {
        print_warning "Could not set ownership to UID 1000 - you may need to run:"
        echo "  sudo chown -R 1000:999 $INSTALL_DIR/models"
        echo "  Or use: $INSTALL_DIR/scripts/fix-model-permissions.sh"
    }
    chmod -R 755 "$INSTALL_DIR/models"

    print_success "AI models installed"
}

select_gpu_device() {
    # Only prompt if GPU is available and multiple GPUs detected
    local gpu_count
    gpu_count=$(nvidia-smi --query-gpu=index --format=csv,noheader,nounits 2>/dev/null | wc -l)

    if [ "$gpu_count" -le 1 ]; then
        return 0
    fi

    echo
    print_info "Multiple GPUs Detected: $gpu_count GPUs available"
    echo
    print_info "Available GPUs:"
    nvidia-smi --query-gpu=index,name,memory.total,memory.free --format=csv,noheader | while IFS=, read -r idx name mem_total mem_free; do
        echo "  [${idx}] ${name} (${mem_total} total, ${mem_free} free)"
    done

    echo
    print_info "Select which GPU to use for transcription processing"
    echo

    # Prompt user for GPU selection
    while true; do
        read -r -p "Enter GPU index to use [0-$((gpu_count - 1))] (default: ${gpu_device_id}): " selected_gpu

        # Use default if empty
        if [ -z "$selected_gpu" ]; then
            selected_gpu=$gpu_device_id
            break
        fi

        # Validate input is a number
        if ! [[ "$selected_gpu" =~ ^[0-9]+$ ]]; then
            print_error "Invalid input. Please enter a number."
            continue
        fi

        # Validate GPU index is within range
        if [ "$selected_gpu" -ge 0 ] && [ "$selected_gpu" -lt "$gpu_count" ]; then
            break
        else
            print_error "Invalid GPU index. Please enter a number between 0 and $((gpu_count - 1))."
        fi
    done

    # Update gpu_device_id with user selection
    gpu_device_id=$selected_gpu

    # Get selected GPU details
    local gpu_name
    local gpu_memory
    gpu_name=$(nvidia-smi --query-gpu=name --format=csv,noheader,nounits -i "$gpu_device_id")
    gpu_memory=$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits -i "$gpu_device_id")

    echo
    print_success "Selected GPU ${gpu_device_id}: ${gpu_name} (${gpu_memory}MB)"
    echo
}

create_env_file() {
    print_header "Creating Environment Configuration"

    # Auto-detect GPU
    local use_gpu="false"
    local gpu_device_id="0"

    if command_exists nvidia-smi && nvidia-smi >/dev/null 2>&1; then
        # Check if NVIDIA Container Toolkit is installed (package check, not container run)
        #
        # `grep -c ... -gt 0`, never `| grep -q` — see the same check in check_gpu_support()
        # above for the measurement. This is the site where it costs the most: under
        # `set -o pipefail` a SIGPIPE'd `dpkg -l` makes the first arm fail when the package
        # IS installed, `||` then tries `rpm -qa` (absent on a Debian host, so it fails too),
        # and the whole offline install is silently configured `use_gpu=false` / `cpu` /
        # `int8` on a working GPU machine — reported to the operator as "GPU support enabled"
        # never appearing, with no error anywhere.
        if [ "$(dpkg -l 2>/dev/null | grep -c nvidia-container-toolkit)" -gt 0 ] ||
            [ "$(rpm -qa 2>/dev/null | grep -c nvidia-container-toolkit)" -gt 0 ]; then
            use_gpu="true"
            print_success "GPU support enabled"

            # Allow user to select GPU if multiple available
            select_gpu_device
        else
            print_warning "NVIDIA GPU detected but Container Toolkit not installed - using CPU mode"
        fi
    fi

    if [ "$use_gpu" = "false" ]; then
        print_info "GPU support disabled (CPU mode)"
    fi

    # Create .env file from template (robust to future .env.example changes)
    print_info "Creating .env configuration from .env.example template..."

    # Check if .env.example exists in package
    if [ ! -f ".env.example" ]; then
        print_error ".env.example not found in package!"
        print_error "Package may be corrupted. Please re-download."
        exit 1
    fi

    # Copy .env.example as base
    cp .env.example "$INSTALL_DIR/.env"

    # Generate all secure credentials using openssl
    print_info "Generating secure credentials..."
    local POSTGRES_PASSWORD
    POSTGRES_PASSWORD=$(openssl rand -hex 32)
    local MINIO_ROOT_PASSWORD
    MINIO_ROOT_PASSWORD=$(openssl rand -hex 32)
    local JWT_SECRET_KEY
    JWT_SECRET_KEY=$(openssl rand -hex 64)
    # ENCRYPTION_KEY: arbitrary high-entropy string used as PBKDF2 master key material; format is not parsed.
    local ENCRYPTION_KEY
    ENCRYPTION_KEY="opentranscribe_$(openssl rand -base64 48)"
    local REDIS_PASSWORD
    REDIS_PASSWORD=$(openssl rand -hex 32)
    local OPENSEARCH_PASSWORD
    OPENSEARCH_PASSWORD=$(openssl rand -hex 32)
    # OPENSEARCH_ADMIN_PASSWORD: only used when OPENSEARCH_SECURITY_ENABLED=true.
    # OpenSearch enforces password complexity (upper+lower+digit+special, >=8);
    # append "Aa1!" to the random base to guarantee all four character classes.
    local OPENSEARCH_ADMIN_PASSWORD
    OPENSEARCH_ADMIN_PASSWORD="$(openssl rand -base64 24)Aa1!"
    local FLOWER_PASSWORD
    FLOWER_PASSWORD=$(openssl rand -hex 16)
    # MinIO server-side encryption key - must be <name>:<base64-32-bytes> or MinIO refuses to start
    # (MINIO_KMS_AUTO_ENCRYPTION=on by default in .env.example)
    local MINIO_KMS_KEY
    MINIO_KMS_KEY="opentranscribe-key:$(openssl rand -base64 32)"

    # Replace placeholders with generated passwords
    sed -i "s|POSTGRES_PASSWORD=.*|POSTGRES_PASSWORD=${POSTGRES_PASSWORD}|g" "$INSTALL_DIR/.env"
    sed -i "s|MINIO_ROOT_PASSWORD=.*|MINIO_ROOT_PASSWORD=${MINIO_ROOT_PASSWORD}|g" "$INSTALL_DIR/.env"
    sed -i "s|JWT_SECRET_KEY=.*|JWT_SECRET_KEY=${JWT_SECRET_KEY}|g" "$INSTALL_DIR/.env"
    sed -i "s|ENCRYPTION_KEY=.*|ENCRYPTION_KEY=${ENCRYPTION_KEY}|g" "$INSTALL_DIR/.env"
    sed -i "s|REDIS_PASSWORD=.*|REDIS_PASSWORD=${REDIS_PASSWORD}|g" "$INSTALL_DIR/.env"
    sed -i "s|OPENSEARCH_PASSWORD=.*|OPENSEARCH_PASSWORD=${OPENSEARCH_PASSWORD}|g" "$INSTALL_DIR/.env"
    sed -i "s|^OPENSEARCH_ADMIN_PASSWORD=.*|OPENSEARCH_ADMIN_PASSWORD=${OPENSEARCH_ADMIN_PASSWORD}|" "$INSTALL_DIR/.env"
    sed -i "s|^FLOWER_PASSWORD=.*|FLOWER_PASSWORD=${FLOWER_PASSWORD}|g" "$INSTALL_DIR/.env"
    sed -i "s|^MINIO_KMS_SECRET_KEY=.*|MINIO_KMS_SECRET_KEY=${MINIO_KMS_KEY}|g" "$INSTALL_DIR/.env"

    # Update hardware-specific settings (auto-detected)
    sed -i "s|USE_GPU=.*|USE_GPU=${use_gpu}|g" "$INSTALL_DIR/.env"
    sed -i "s|GPU_DEVICE_ID=.*|GPU_DEVICE_ID=${gpu_device_id}|g" "$INSTALL_DIR/.env"

    # Update installation-specific paths
    sed -i "s|MODEL_CACHE_DIR=.*|MODEL_CACHE_DIR=${INSTALL_DIR}/models|g" "$INSTALL_DIR/.env"
    # Note: TEMP_DIR no longer needs override - all containers use /app/temp internally
    # Explicit TEMP_DIR=/app/temp set in docker-compose.yml for all backend services

    # Enable offline mode for HuggingFace. .env.example ships the key ACTIVE (HF_HUB_OFFLINE=0), so
    # the pattern must match it with or without a leading `#` — an uncomment-only pattern matched
    # nothing and left every install at 0.
    sed -i "s|^#\?[[:space:]]*HF_HUB_OFFLINE=.*|HF_HUB_OFFLINE=1|g" "$INSTALL_DIR/.env"

    # Note: Database schema is managed by Alembic migrations on backend startup

    print_success "Environment configuration created (using .env.example template)"
    print_info "✓ Secure credentials auto-generated (64-char JWT/encryption, 32-char passwords)"
    print_info "✓ Offline mode enabled (HF_HUB_OFFLINE=1) - AI models pre-installed"
    print_info "✓ HUGGINGFACE_TOKEN not required for offline operation"
}

set_permissions() {
    print_header "Setting Permissions"

    print_info "Setting directory permissions..."

    chown -R root:root "$INSTALL_DIR"
    chmod -R 755 "$INSTALL_DIR"
    # .env holds generated secrets — lock it down to owner-only AFTER the recursive
    # 755 above so it isn't re-loosened to world-readable.
    chmod 600 "$INSTALL_DIR/.env"

    print_success "Permissions set"
}

#######################
# POST-INSTALL
#######################

post_install_info() {
    print_header "Installation Complete!"

    echo -e "${GREEN}✅ OpenTranscribe has been installed successfully!${NC}\n"

    echo -e "${CYAN}Installation Location:${NC}"
    echo -e "  $INSTALL_DIR\n"

    echo -e "${CYAN}Next Steps:${NC}"
    echo -e "  1. ${YELLOW}Edit configuration:${NC}"
    echo -e "     sudo nano $INSTALL_DIR/.env"
    echo -e "     (No HUGGINGFACE_TOKEN is needed: models are pre-installed and HF_HUB_OFFLINE=1)\n"

    echo -e "  2. ${YELLOW}Start OpenTranscribe:${NC}"
    echo -e "     cd $INSTALL_DIR"
    echo -e "     sudo ./opentr.sh start\n"

    echo -e "  3. ${YELLOW}Access the application:${NC}"
    echo -e "     http://localhost:5173\n"

    echo -e "${CYAN}Management Commands:${NC}"
    echo -e "  cd $INSTALL_DIR"
    echo -e "  sudo ./opentr.sh start     ${BLUE}# Start all services${NC}"
    echo -e "  sudo ./opentr.sh stop      ${BLUE}# Stop all services${NC}"
    echo -e "  sudo ./opentr.sh status    ${BLUE}# Check service status${NC}"
    echo -e "  sudo ./opentr.sh logs      ${BLUE}# View logs${NC}"
    echo -e "  sudo ./opentr.sh restart   ${BLUE}# Restart services${NC}\n"

    echo -e "${CYAN}Documentation:${NC}"
    echo -e "  $SCRIPT_DIR/README-OFFLINE.md\n"

    if [ "${use_gpu:-false}" = "false" ]; then
        echo -e "${YELLOW}⚠️  WARNING: Running in CPU mode${NC}"
        echo -e "   Transcription will be significantly slower without GPU\n"
    fi

    print_success "Installation complete! 🎉"
}

#######################
# CLEANUP
#######################

cleanup() {
    if [ $? -ne 0 ]; then
        print_error "Installation failed"
        print_info "Check the error messages above"
        exit 1
    fi
}

trap cleanup EXIT

#######################
# MAIN
#######################

main() {
    print_header "OpenTranscribe Offline Installer"

    print_info "This will install OpenTranscribe to: $INSTALL_DIR"
    print_warning "This process will take 30-60 minutes"
    echo

    read -p "Continue with installation? (y/N) " -n 1 -r
    echo
    if [[ ! $REPLY =~ ^[Yy]$ ]]; then
        print_info "Installation cancelled"
        exit 0
    fi

    # Check root
    check_root

    # Run installation steps
    validate_system
    verify_package
    migrate_existing_install
    load_docker_images
    install_files
    install_models
    create_env_file
    set_permissions
    post_install_info
}

# Run main function
main
