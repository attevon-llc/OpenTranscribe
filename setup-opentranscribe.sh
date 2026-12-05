#!/bin/bash
# OpenTranscribe Cross-Platform Setup Script
#
# Environment variables:
#   OPENTRANSCRIBE_BRANCH      Git branch to download files from (default: master)
#   OPENTRANSCRIBE_UNATTENDED  When non-empty, skip all interactive prompts and
#                              use safe defaults or pre-set environment variables
#                              (used by CI and release-test harnesses)
#   OPENTRANSCRIBE_FORCE_CPU   When non-empty, run on the CPU and probe no GPU at
#                              all. Equivalent to --cpu. For hosts where Docker
#                              lists the NVIDIA runtime but GPU passthrough is
#                              broken (usually WSL2 without a WSL-capable Windows
#                              driver), where every GPU container dies at start
#                              with an nvidia-container-cli adapter error.
#   OPENTRANSCRIBE_LITE        When non-empty, install the CPU-only lite deployment
#                              (opentranscribe-backend-lite + cloud ASR) and persist
#                              DEPLOYMENT_MODE=lite. Equivalent to --lite; implies
#                              OPENTRANSCRIBE_FORCE_CPU, since that image ships no
#                              CUDA runtime. This is distinct from FORCE_CPU alone,
#                              which still runs the full CUDA image without a GPU.
#
# Env vars honored in unattended mode (all optional; any can be pre-set):
#   PROJECT_DIR                Where to install (default: ./opentranscribe)
#   HUGGINGFACE_TOKEN          PyAnnote HuggingFace token
#   WHISPER_MODEL              Whisper model id (e.g. large-v3-turbo)
#   OPENSEARCH_MODELS          OpenSearch embedding model id
#   GPU_DEVICE_ID              CUDA device index to pin (default: 0)
#   LLM_PROVIDER               vllm|openai|ollama|anthropic|openrouter (default: vllm, no-op)
#   NGINX_SERVER_NAME          If set, enables HTTPS/NGINX setup; else skipped
#   VLLM_BASE_URL, VLLM_API_KEY, VLLM_MODEL_NAME
#   OPENAI_API_KEY, OPENAI_MODEL_NAME
#   OLLAMA_BASE_URL, OLLAMA_MODEL_NAME
#   ANTHROPIC_API_KEY, ANTHROPIC_MODEL_NAME
#   OPENROUTER_API_KEY, OPENROUTER_MODEL_NAME

set -uo pipefail
set -e

YELLOW='\033[1;33m'
GREEN='\033[0;32m'
RED='\033[0;31m'
BLUE='\033[0;34m'
CYAN='\033[0;36m'
NC='\033[0m' # No Color

# ===== standalone fallbacks for scripts/common.sh helpers =====

# Fallback definition: this script is the BOOTSTRAP -- it runs before scripts/ is
# guaranteed to exist locally (a fresh `curl | bash` fetches this file alone), so it
# cannot `source scripts/common.sh` the way opentr.sh/opentranscribe.sh do. Identical
# body to common.sh's ensure_env_permissions(); that one wins if this script is ever
# run from a checkout where it has already been sourced. Issue #857: `.env` holds
# JWT_SECRET_KEY, ENCRYPTION_KEY and every DB/MinIO/OpenSearch/Redis password, and
# `cp .env.example .env` inherits the umask (0644 on a default host).
if ! declare -F ensure_env_permissions >/dev/null 2>&1; then
    ensure_env_permissions() {
        local env_file="${1:-.env}"
        [ -f "$env_file" ] || return 0
        chmod 600 "$env_file" 2>/dev/null \
            || echo "⚠️  Could not chmod 600 ${env_file} — it may be world-readable."
    }
fi

# Fallback definitions: this script is standalone and scripts/common.sh may be absent or
# older. Identical bodies to common.sh's ot_is_valid_hostname() / ot_detect_lan_ip();
# common.sh's win when present. Pinned by backend/tests/unit/test_lan_install_scripts.py.
if ! declare -F ot_is_valid_hostname >/dev/null 2>&1; then
    ot_is_valid_hostname() {
        local name="${1:-}"
        [[ ${#name} -le 253 && "$name" =~ ^[a-zA-Z0-9]([a-zA-Z0-9.-]*[a-zA-Z0-9])?$ ]]
    }
fi

if ! declare -F ot_detect_lan_ip >/dev/null 2>&1; then
    ot_detect_lan_ip() {
        local ip="" iface=""
        if command -v ip >/dev/null 2>&1; then
            ip=$(ip -4 route get 1.1.1.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p' | head -1)
        fi
        if [ -z "$ip" ] && command -v route >/dev/null 2>&1; then
            iface=$(route -n get default 2>/dev/null | awk '/interface:/ {print $2; exit}')
            if [ -n "$iface" ]; then
                ip=$(ipconfig getifaddr "$iface" 2>/dev/null || ifconfig "$iface" 2>/dev/null | awk '/inet / {print $2; exit}')
            fi
        fi
        if [[ "$ip" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]]; then
            echo "$ip"
        fi
        return 0
    }
fi

# ===== output helpers =====

# When OPENTRANSCRIBE_UNATTENDED is set, interactive prompts are skipped and
# pre-set environment variables (or safe defaults) are used instead.
is_unattended() {
    [[ -n "${OPENTRANSCRIBE_UNATTENDED:-}" ]]
}

# ot_log_unattended: emit a log line when a prompt is skipped in unattended mode
ot_log_unattended() {
    echo -e "${BLUE}[unattended]${NC} $*"
}

# Helper functions for colored output
print_success() {
    echo -e "${GREEN}✓ $1${NC}"
}

print_warning() {
    echo -e "${YELLOW}⚠️  $1${NC}"
}

print_error() {
    echo -e "${RED}❌ $1${NC}"
}

print_info() {
    echo -e "${BLUE}ℹ️  $1${NC}"
}

print_header() {
    echo ""
    echo -e "${BLUE}═══════════════════════════════════════════${NC}"
    echo -e "${BLUE}$1${NC}"
    echo -e "${BLUE}═══════════════════════════════════════════${NC}"
    echo ""
}

# ===== state and install mode flags =====

echo -e "${YELLOW}OpenTranscribe Cross-Platform Setup Script${NC}"
echo "Automatic hardware detection and configuration for CUDA, MPS, and CPU"
echo ""

# Global variables
PROJECT_DIR="opentranscribe"
DETECTED_PLATFORM=""
DETECTED_DEVICE=""
COMPUTE_TYPE=""
BATCH_SIZE=""
DOCKER_RUNTIME=""
USE_GPU_RUNTIME="false"
# Cross-function globals read by the summary/HTTPS sections. Pre-initialised so
# `set -u` cannot trip if a code path is skipped before they are assigned.
ARCH=""
GPU_COUNT=0
GPU_DEVICE_ID=0
GPU_NAME=""
GPU_MEMORY=""
NGINX_SERVER_NAME=""
SSL_CONFIGURED=false
# FORCE_CPU: "true" installs for CPU-only use even when a GPU is present. Set here from
# OPENTRANSCRIBE_FORCE_CPU (any non-empty value) and later by --cpu in main.
FORCE_CPU="${OPENTRANSCRIBE_FORCE_CPU:+true}"
FORCE_CPU="${FORCE_CPU:-false}"

# LITE_MODE: when "true", persist DEPLOYMENT_MODE=lite into .env so the install runs the
# CPU-only image (davidamacey/opentranscribe-backend-lite) with cloud ASR, via
# opentranscribe.sh's get_compose_files() lite branch.
#
# Before this existed, DEPLOYMENT_MODE was written by the installer NOWHERE — the string
# appears zero times in the pre-#667 installer — while opentranscribe.sh read it in four
# places. So the shipped lite shape was reachable only by hand-editing .env after install,
# or incidentally on arm64 (where arm64_deployment_preflight EXPORTS it per-run because the
# CUDA image has no arm64 leg, without persisting it). `--lite` was additionally swallowed
# by the unknown-argument arm below, which warned and then performed a FULL install — the
# worst of both, since the warning scrolls past in a curl|bash and the user believes they
# asked for lite.
#
# --lite implies --cpu: the lite image ships no CUDA runtime at all, so a GPU overlay over
# it can only fail. The reverse is NOT true — --cpu on the full image is a supported shape
# (CUDA runtime present, unused), which is why these stay two flags rather than one.
LITE_MODE="false"
if [[ -n "${OPENTRANSCRIBE_LITE:-}" ]]; then
    LITE_MODE="true"
    FORCE_CPU="true"
fi

# ===== platform and GPU detection =====

# cpu_forced: the one answer to "did the operator choose CPU-only", whether by --cpu, by
# OPENTRANSCRIBE_FORCE_CPU, or because --lite implies it. Detection, the summary and the
# announcements all ask this instead of comparing FORCE_CPU themselves.
cpu_forced() {
    [[ "$FORCE_CPU" == "true" ]]
}

detect_platform() {
    echo -e "${BLUE}🔍 Detecting platform and hardware...${NC}"

    # Detect OS and Architecture
    DETECTED_PLATFORM=$(uname -s | tr '[:upper:]' '[:lower:]')
    ARCH=$(uname -m)

    case "$DETECTED_PLATFORM" in
        "linux")
            echo "✓ Detected: Linux ($ARCH)"
            ;;
        "darwin")
            DETECTED_PLATFORM="macos"
            echo "✓ Detected: macOS ($ARCH)"
            ;;
        "mingw"*|"msys"*|"cygwin"*)
            DETECTED_PLATFORM="windows"
            echo "✓ Detected: Windows ($ARCH)"
            ;;
        *)
            echo "⚠️  Unknown platform: $DETECTED_PLATFORM ($ARCH)"
            ;;
    esac

    # Detect hardware acceleration
    detect_hardware_acceleration
}

# Count the CPU cores for optimisation (Linux nproc, then macOS sysctl, then a safe default).
detect_cpu_cores() {
    if command -v nproc &> /dev/null; then
        CPU_CORES=$(nproc)
    elif command -v sysctl &> /dev/null; then
        CPU_CORES=$(sysctl -n hw.ncpu)
    else
        CPU_CORES=4
    fi
    echo "✓ Detected $CPU_CORES CPU cores"
}

# Fall back to the CPU settings shared by every "no usable accelerator" path.
use_cpu_defaults() {
    DETECTED_DEVICE="cpu"
    COMPUTE_TYPE="int8"
    BATCH_SIZE="4"
}

# Check for an NVIDIA GPU (CUDA); sets the CUDA settings and ACCELERATOR_FOUND=true when
# one answers. Called as a plain statement, never in an `if` condition, so `set -e` stays
# active inside it exactly as it was when this was inline.
detect_nvidia_gpu() {
    command -v nvidia-smi &> /dev/null || return 0
    nvidia-smi &> /dev/null || return 0

    echo "✓ NVIDIA GPU detected"
    nvidia-smi --query-gpu=index,name,memory.total --format=csv,noheader
    DETECTED_DEVICE="cuda"
    COMPUTE_TYPE="float16"
    BATCH_SIZE="16"
    USE_GPU_RUNTIME="true"

    # Get count of available GPUs. Captured once and reused below, so the
    # device list is queried a single time rather than through two pipelines.
    GPU_INDEXES=$(nvidia-smi --query-gpu=index --format=csv,noheader,nounits)
    GPU_COUNT=$(printf '%s\n' "$GPU_INDEXES" | wc -l)

    # Get default GPU (first available).
    #
    # `head -n1` on the SECOND line of a `set -euo pipefail` script is the other
    # half of the SIGPIPE hazard documented on docker_runtime_has_nvidia(): head
    # exits after one line, nvidia-smi can take SIGPIPE (141), pipefail promotes
    # that to the pipeline's status, and under `set -e` an unguarded assignment
    # aborts the INSTALLER mid-run — measured:
    #   bash -c 'set -euo pipefail; v="$(cat 2MB | head -1)"; echo REACHED'
    # exits 141 and never prints. `wc -l` above reads to EOF and is unaffected.
    # Reuse its already-captured output instead of a second pipeline.
    DEFAULT_GPU="${GPU_INDEXES%%$'\n'*}"
    GPU_DEVICE_ID=${DEFAULT_GPU:-0}
    ACCELERATOR_FOUND=true
}

# Check for Apple Silicon (MPS); sets ACCELERATOR_FOUND=true on an arm64 Mac. Plain
# statement for the same `set -e` reason as detect_nvidia_gpu.
detect_apple_silicon() {
    [[ "$DETECTED_PLATFORM" == "macos" ]] || return 0
    if [[ $(uname -m) != "arm64" ]]; then
        echo "✓ Intel Mac detected"
        return 0
    fi

    echo "✓ Apple Silicon detected (M1/M2)"
    DETECTED_DEVICE="mps"
    COMPUTE_TYPE="float32"
    BATCH_SIZE="8"

    # Check macOS version for MPS support (requires macOS 12.3+)
    local macos_version
    macos_version=$(sw_vers -productVersion)
    if [[ $(echo "$macos_version" | cut -d. -f1) -ge 12 ]] && [[ $(echo "$macos_version" | cut -d. -f2) -ge 3 ]]; then
        echo "✓ macOS $macos_version supports MPS acceleration"
    else
        echo "⚠️  macOS $macos_version detected, MPS requires 12.3+, falling back to CPU"
        DETECTED_DEVICE="cpu"
    fi
    ACCELERATOR_FOUND=true
}

detect_hardware_acceleration() {
    DETECTED_DEVICE="cpu"  # Default fallback

    # CPU-only on request: probe nothing GPU-related, because on the hosts this exists
    # for even asking Docker or nvidia-smi gives a misleading "GPU available" answer.
    # What keeps later starts off the GPU is FORCE_CPU_MODE=true, written to .env from
    # FORCE_CPU and read by opentranscribe.sh's force_cpu_mode_requested; USE_GPU in
    # .env is not consulted when the compose overlays are chosen.
    if cpu_forced; then
        echo "✓ CPU-only mode requested (--cpu or OPENTRANSCRIBE_FORCE_CPU)"
        echo "  Skipping GPU detection"
        use_cpu_defaults
        USE_GPU_RUNTIME="false"
        detect_cpu_cores
        return
    fi

    ACCELERATOR_FOUND=false
    detect_nvidia_gpu
    if [[ "$ACCELERATOR_FOUND" == "true" ]]; then
        return
    fi

    detect_apple_silicon
    if [[ "$ACCELERATOR_FOUND" == "true" ]]; then
        return
    fi

    # CPU fallback
    echo "ℹ️  Using CPU processing (no GPU acceleration detected)"
    use_cpu_defaults
    detect_cpu_cores
}

# Does the Docker daemon expose the NVIDIA container runtime?
#
#   0 = yes · 1 = checked, and no · 2 = COULD NOT CHECK (daemon gave nothing usable)
#
# ⚠️ DUPLICATED, DELIBERATELY, FROM opentr.sh's docker_runtime_has_nvidia().
# This script is fetched and run standalone (`curl -fsSL … | bash`), so it can have
# no sourcing dependency on anything in the repo — a shared library would break the
# documented one-liner install. The two copies MUST MOVE TOGETHER; opentr.sh's copy
# carries the same warning pointing back here.
#
# ⚠️ NEVER WRITE THIS AS `docker info | grep -q nvidia`. That is exactly what it was.
# This script runs under `set -uo pipefail` (see the top of the file), and `grep -q`
# exits at its first match while `docker info` is still writing; `docker info` then
# dies with SIGPIPE (141) and `pipefail` makes that the PIPELINE's status — so a
# MATCH is read as a NON-match. It is a race, so it is intermittent: measured on a
# developer host, idle, at roughly one inversion per 200-600 invocations (`rc=141`).
#
# `set -e` does NOT also abort here, and that is worse rather than better: a pipeline
# used as an `if` condition is exempt from errexit, so the only symptom is the wrong
# answer, silently.
#
# WHY THIS MATTERS MORE HERE THAN ANYWHERE ELSE IN THE REPO. In the dev stack the
# same inversion is transient — the next `./opentr.sh start dev` re-probes and gets
# it right. Here the verdict is PERSISTED: configure_environment() writes
# DETECTED_DEVICE, USE_NVIDIA_RUNTIME and COMPUTE_TYPE into the user's .env, and
# nothing ever re-detects. One unlucky probe therefore pins a real GPU host to CPU
# permanently, with no symptom other than "this is slow" and no way back short of
# hand-editing .env. Capturing into a variable first means there is no pipe to break.
docker_runtime_has_nvidia() {
    local info="" rc=0 attempt=0
    for attempt in 1 2 3; do
        info="$(docker info 2>/dev/null)"
        rc=$?
        if [ "$rc" -eq 0 ] && [ -n "$info" ]; then
            break
        fi
        if [ "$attempt" -lt 3 ]; then
            sleep 1
        fi
    done

    if [ "$rc" -ne 0 ] || [ -z "$info" ]; then
        return 2
    fi

    case "$info" in
        *nvidia*) return 0 ;;
        *)        return 1 ;;
    esac
}

# 0 = GPU + container runtime usable · 1 = definitively not · 2 = could not determine.
# The 2 is propagated rather than collapsed into 1 because the caller PERSISTS the
# answer — see configure_docker_runtime().
check_gpu_support() {
    # Check for NVIDIA GPUs
    if command -v nvidia-smi &> /dev/null; then
        echo "✅ NVIDIA GPU detected:"
        nvidia-smi --query-gpu=name --format=csv,noheader
    else
        echo "❌ No NVIDIA GPU detected or nvidia-smi not found"
        return 1
    fi

    # Check for NVIDIA container runtime
    local runtime_rc=0
    docker_runtime_has_nvidia
    runtime_rc=$?
    case "$runtime_rc" in
        0)
            echo "✅ NVIDIA Container Runtime is properly configured"
            return 0
            ;;
        2)
            echo "⚠️  Could not determine whether the NVIDIA Container Runtime is configured"
            echo "   (\`docker info\` returned nothing usable after 3 attempts)"
            return 2
            ;;
        *)
            echo "❌ NVIDIA Container Runtime is not properly configured"
            return 1
            ;;
    esac
}

# The GPU is present but whether Docker can use it could not be determined (check_gpu_support rc 2).
docker_runtime_undetermined() {
    # ⚠️ COULD NOT DETERMINE. This branch must NEVER reach fallback_to_cpu().
    #
    # Every other decision this installer makes can be re-run; this one is
    # written to the user's .env by configure_environment() (DETECTED_DEVICE,
    # USE_NVIDIA_RUNTIME, COMPUTE_TYPE) and is never re-detected. Persisting a
    # *guess* is the actual harm: it silently converts "docker was busy for a
    # moment" into "this deployment is CPU-only forever", on a host the user
    # bought a GPU for. Refusing costs one re-run; guessing costs a permanently
    # degraded install that presents only as slowness.
    #
    # We know the user wants GPU: this whole block is gated on USE_GPU_RUNTIME
    # and DETECTED_DEVICE=cuda, and nvidia-smi already succeeded inside
    # check_gpu_support. So there is a real, deliberate CPU path available
    # (--cpu / OPENTRANSCRIBE_FORCE_CPU=1) that this user did not take, and
    # naming it is a better answer than choosing it for them.
    echo ""
    echo -e "${YELLOW}⚠️  COULD NOT DETERMINE whether the NVIDIA Container Toolkit is configured.${NC}"
    echo "   This host HAS an NVIDIA GPU (nvidia-smi answered), but \`docker info\`"
    echo "   did not respond usably after 3 attempts — usually a busy or restarting"
    echo "   Docker daemon."
    echo ""
    echo "   Refusing to guess: the GPU/CPU decision is written to .env here and is"
    echo "   never re-detected, so a wrong guess would pin this install to CPU"
    echo "   permanently with no symptom other than slowness."
    echo ""
    echo "   What to do:"
    echo "   1. Wait for Docker to settle and re-run this installer, or"
    echo "   2. Check the daemon:  docker info"
    echo "   3. Install CPU-only ON PURPOSE:  --cpu   (or OPENTRANSCRIBE_FORCE_CPU=1)"
    echo ""
    if is_unattended; then
        ot_log_unattended "Aborting: GPU runtime undetermined, and unattended mode must not persist a guess. Re-run, or pass --cpu / OPENTRANSCRIBE_FORCE_CPU=1 to choose CPU deliberately."
        exit 1
    fi
    read -p "Continue and install in CPU mode anyway? (y/N) " -n 1 -r </dev/tty
    echo
    if [[ ! $REPLY =~ ^[Yy]$ ]]; then
        print_error "Setup cancelled — GPU support could not be verified."
        exit 1
    fi
    echo -e "${YELLOW}⚠️  Continuing in CPU mode at your request.${NC}"
    fallback_to_cpu
}

# check_gpu_support said no: the NVIDIA Container Toolkit is not usable, so fall back to the CPU.
docker_runtime_toolkit_failed() {
    echo -e "${RED}❌ NVIDIA Container Toolkit tests failed${NC}"
    echo ""
    echo "Possible solutions:"
    echo "1. Install NVIDIA Container Toolkit:"
    echo "   https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/install-guide.html"
    echo "2. Restart Docker daemon after installation"
    echo "3. Check NVIDIA driver installation with: nvidia-smi"
    echo ""
    echo -e "${YELLOW}⚠️  Automatically falling back to CPU mode...${NC}"
    fallback_to_cpu
}

configure_docker_runtime() {
    echo -e "${BLUE}🐳 Configuring Docker runtime...${NC}"

    if [[ "$USE_GPU_RUNTIME" == "true" && "$DETECTED_DEVICE" == "cuda" ]]; then
        echo "🧪 Testing NVIDIA Container Toolkit..."

        # `if check_gpu_support; then` collapses 1 and 2 into one branch, which is
        # precisely what must not happen here — capture the code instead.
        local gpu_rc=0
        check_gpu_support || gpu_rc=$?
        if [ "$gpu_rc" -eq 0 ]; then
            echo -e "${GREEN}✅ NVIDIA Container Toolkit fully functional${NC}"
            DOCKER_RUNTIME="nvidia"
        elif [ "$gpu_rc" -eq 2 ]; then
            docker_runtime_undetermined
        else
            docker_runtime_toolkit_failed
        fi
    else
        DOCKER_RUNTIME="default"
        echo "✓ Using default Docker runtime"
    fi
}

fallback_to_cpu() {
    DETECTED_DEVICE="cpu"
    COMPUTE_TYPE="int8"
    BATCH_SIZE="4"
    USE_GPU_RUNTIME="false"
    DOCKER_RUNTIME="default"
}

# ===== prerequisite checks =====

check_network_connectivity() {
    echo -e "${BLUE}🌐 Checking network connectivity...${NC}"

    # Test GitHub connectivity
    if ! curl -s --connect-timeout 5 --max-time 10 https://raw.githubusercontent.com > /dev/null 2>&1; then
        echo -e "${YELLOW}⚠️  GitHub may not be accessible for downloading files${NC}"
        echo "This could affect the setup process. Please check your internet connection."
        echo ""
        if is_unattended; then
            ot_log_unattended "Aborting on network check failure (unattended mode cannot continue without GitHub)."
            exit 1
        fi
        read -p "Do you want to continue anyway? (y/N) " -n 1 -r </dev/tty
        echo
        if [[ ! $REPLY =~ ^[Yy]$ ]]; then
            echo "Setup cancelled by user."
            exit 1
        fi
    else
        echo "✓ Network connectivity verified"
    fi
}

check_dependencies() {
    echo -e "${BLUE}📋 Checking dependencies...${NC}"

    # Check for curl
    if ! command -v curl &> /dev/null; then
        echo -e "${RED}❌ curl is not installed${NC}"
        echo "curl is required to download configuration files."
        echo "Please install curl and try again."
        exit 1
    else
        echo "✓ curl detected"
    fi

    # Check for openssl (verifies the release signature)
    if ! command -v openssl &> /dev/null; then
        echo -e "${RED}❌ openssl is not installed${NC}"
        echo "openssl is required to verify the signature of the downloaded files."
        echo "Please install openssl and try again."
        exit 1
    else
        echo "✓ openssl detected"
    fi

    # Check for Docker
    if ! command -v docker &> /dev/null; then
        echo -e "${RED}❌ Docker is not installed${NC}"
        echo "Visit https://docs.docker.com/get-docker/ for installation instructions."
        exit 1
    else
        docker_version=$(docker --version | cut -d' ' -f3 | cut -d',' -f1)
        echo "✓ Docker $docker_version detected"
    fi

    # Check for Docker Compose
    if ! docker compose version &> /dev/null; then
        echo -e "${RED}❌ Docker Compose is not installed or not in PATH${NC}"
        echo "Visit https://docs.docker.com/compose/install/ for installation instructions."
        exit 1
    else
        compose_version=$(docker compose version --short)
        echo "✓ Docker Compose $compose_version detected"
    fi

    # Check if Docker daemon is running
    local docker_check_output
    if ! docker_check_output=$(docker info 2>&1); then
        if echo "$docker_check_output" | grep -qi "permission denied"; then
            echo -e "${RED}❌ Permission denied accessing Docker.${NC}"
            echo ""
            echo "Your user ($USER) is not in the 'docker' group."
            echo "Run:  sudo usermod -aG docker \$USER  then log out and back in."
            echo "Or re-run this script with sudo."
        elif echo "$docker_check_output" | grep -qi "cannot connect\|is the docker daemon running\|no such file"; then
            echo -e "${RED}❌ Docker daemon is not running.${NC}"
            echo "Run:  sudo systemctl start docker"
            echo "To start on boot:  sudo systemctl enable docker"
        else
            echo -e "${RED}❌ Failed to connect to Docker.${NC}"
            echo "$docker_check_output"
        fi
        exit 1
    else
        echo "✓ Docker daemon is running"
    fi

    # Check network connectivity
    check_network_connectivity
}

# ===== project files and manifest download =====

setup_project_directory() {
    echo -e "${BLUE}📁 Setting up project directory...${NC}"

    # Create and enter project directory
    mkdir -p "$PROJECT_DIR"
    cd "$PROJECT_DIR"
    # Resolve to absolute path so later cd calls work regardless of cwd changes
    PROJECT_DIR="$(pwd)"
    echo "✓ Created project directory: $PROJECT_DIR"
}

create_database_files() {
    echo "✓ Downloading database initialization files..."

    # Create database directory
    mkdir -p database

    # Note: Database schema is managed by Alembic migrations - no init_db.sql download needed
}

create_configuration_files() {
    echo -e "${BLUE}📄 Creating configuration files...${NC}"

    # Create database initialization files
    create_database_files

    # Directory structure the manifest cannot express: it lists files, and an
    # empty directory is not a file. nginx/ssl is where generate-ssl-cert.sh
    # writes, and it must exist before the user runs setup-ssl.
    mkdir -p nginx/ssl
    mkdir -p scripts
    touch nginx/ssl/.gitkeep

    # Download every deployment artifact release-manifest.txt lists.
    download_release_manifest_artifacts

    # Validate all downloaded files
    if ! validate_downloaded_files; then
        echo -e "${RED}❌ File validation failed${NC}"
        exit 1
    fi
}

# Resolve which release this install pins to.
#
# WHY PIN AT ALL
#
# Before this, the installer downloaded compose files from master HEAD while the
# compose files pulled `:latest` images. A user therefore got tip-of-master
# configuration married to whenever-images-were-last-pushed — two moving parts
# that were never tested together, no way to install a specific release, and no
# way to roll back. Pinning makes an install reproducible.
#
# RESOLUTION ORDER
#   1. --version / OPENTRANSCRIBE_VERSION  — explicit wins
#   2. --branch / OPENTRANSCRIBE_BRANCH    — testing; unpinned, loudly announced
#   3. the latest GitHub Release           — the default
#
# The GitHub *Release* is deliberately the source, not the newest git tag. The
# release is published as the LAST step of the release process, after the images
# are promoted; a raw tag appears 30-90 minutes earlier, so resolving to it would
# hand new users a version whose images do not exist yet.
#
# Sets OPENTRANSCRIBE_BRANCH (the ref every download function already reads, so
# one assignment pins all of them) and OT_IMAGE_TAG (interpolated by the compose
# files as ${OT_IMAGE_TAG:-latest}).
resolve_install_ref() {
    if [ -n "${OPENTRANSCRIBE_VERSION:-}" ]; then
        OT_IMAGE_TAG="${OPENTRANSCRIBE_VERSION}"
        case "$OT_IMAGE_TAG" in [0-9]*) OT_IMAGE_TAG="v${OT_IMAGE_TAG}" ;; esac  # only a bare number gains its v
        OPENTRANSCRIBE_BRANCH="$OT_IMAGE_TAG"
        print_info "Installing pinned release: $OT_IMAGE_TAG"
        return 0
    fi

    if [ -n "${OPENTRANSCRIBE_BRANCH:-}" ]; then
        OT_IMAGE_TAG="latest"
        print_warning "Installing from branch '${OPENTRANSCRIBE_BRANCH}' with :latest images."
        print_warning "This is a TESTING install: it is not reproducible and cannot be rolled back."
        return 0
    fi

    print_info "Resolving the latest published release..."
    # Retry before giving up. The unauthenticated GitHub API is rate-limited to 60/hour
    # PER IP, so on any shared or NAT'd address -- a company network, a cloud host, CI --
    # a single call failing is ordinary rather than exceptional, and without a retry that
    # ends a real user's `curl | bash` install outright. Caught by the install-path gate
    # on 2026-09-06, where the same job failed and then passed on a re-run with no code
    # change; the gate was right, the installer was fragile.
    local resolved="" _attempt
    for _attempt in 1 2 3; do
        resolved=$(curl -fsSL --connect-timeout 10 --max-time 20 \
            "https://api.github.com/repos/attevon-llc/OpenTranscribe/releases/latest" 2>/dev/null \
            | grep -m1 '"tag_name"' | sed -E 's/.*"(v?[0-9]+\.[0-9]+\.[0-9]+)".*/\1/' || true)
        [ -n "$resolved" ] && break
        [ "$_attempt" -lt 3 ] && sleep $((_attempt * 3))
    done

    if [ -z "$resolved" ] || ! echo "$resolved" | grep -qE '^v?[0-9]+\.[0-9]+\.[0-9]+$'; then
        # Unauthenticated GitHub API is rate-limited to 60/hour per IP, so a
        # failure here is expected on a shared address. NEVER silently fall back
        # to master: that would reintroduce the unpinned install this replaced.
        print_error "Could not determine the latest release (GitHub API unavailable or rate-limited)."
        print_info "Retry later, or choose explicitly:"
        print_info "  --version vX.Y.Z    install a specific release"
        print_info "  --branch master     install from master (testing, unpinned)"
        exit 1
    fi

    case "$resolved" in v*) ;; *) resolved="v${resolved}" ;; esac
    OT_IMAGE_TAG="$resolved"
    OPENTRANSCRIBE_BRANCH="$resolved"
    print_success "Installing release $OT_IMAGE_TAG"
}

# The repo's default branch, asked for at runtime rather than written down.
#
# Every hardcoded "master" in a download URL is a rename waiting to break installs, and
# this script is about to be served from a branch that is renamed. Resolve it instead.
# Echoes empty on any failure (offline, rate-limited, malformed) — callers MUST treat
# empty as "no fallback available" and fail closed rather than guessing a name.
resolve_default_branch() {
    curl -fsSL --connect-timeout 10 --max-time 20 \
        "https://api.github.com/repos/attevon-llc/OpenTranscribe" 2>/dev/null |
        grep -m1 '"default_branch"' |
        sed -E 's/.*"default_branch"[[:space:]]*:[[:space:]]*"([^"]+)".*/\1/' || true
}

# Download every artifact listed in release-manifest.txt, at the resolved install ref.
#
# The file list lives in release-manifest.txt, NOT in this script. This installer used to
# keep its own hardcoded list, and the two drifted: docker-compose.blackwell.yml and
# docker-compose.backup.yml were listed in the manifest and downloaded by
# `opentranscribe.sh update-full`, but never by a fresh install. Because
# get_compose_files() guards overlay selection with `[ -f ... ]`, the miss was SILENT —
# a fresh install on a Blackwell (SM_121) card fell back to the generic GPU overlay and
# then crashed in NVRTC on the first transcription, which is the app's core function
# (see docs/BLACKWELL_SETUP.md, issue #640).
#
# Mirrors the replay loop in opentranscribe.sh's update-full arm, with the same
# optional/exec/preserve flag semantics, plus this script's retry-and-timeout behaviour.
# Adding a file to a deployment is now a one-line change in release-manifest.txt.
# ---------------------------------------------------------------------------------------
# Release signature verification (docs/design/update_signing_plan.md). This installer is a standalone
# `curl | bash` file and cannot source a helper, so the verifier is embedded verbatim. DO NOT EDIT
# between the markers: edit scripts/lib/release-verify.sh and run
# `scripts/release/signing-keys.sh sync` (test_release_signing_verify.py fails on any difference).
# ---------------------------------------------------------------------------------------
# --- BEGIN release-verify (verbatim copy of scripts/lib/release-verify.sh, minus its shebang) ---
# Release signature verification, sourced by opentranscribe.sh (update-full) and embedded verbatim in
# setup-opentranscribe.sh (a standalone `curl | bash` file cannot source a helper). The installer's copy
# sits between its release-verify BEGIN/END markers; `scripts/release/signing-keys.sh sync` rewrites it
# and test_release_signing_verify.py fails when the two differ.
#
# WHAT IS VERIFIED
#
# The release pipeline publishes, as GitHub Release assets of the tag:
#   release-artifacts.sums       "# opentranscribe-release-sums v1 <tag>" then "<sha256>  <path>" lines
#   release-artifacts.sums.sig   ECDSA P-256 / SHA-256 signature over that file, by ONE key of the keyring
#                                (the same signature is recorded in the public Sigstore log, Rekor)
# This file fetches them, checks the signature against every key of the embedded keyring, checks the header names
# the requested ref (a valid signature for another release is not replayable as it), and then accepts a
# manifest artifact only when its SHA-256 equals the signed line. Design and reasoning:
# docs/design/update_signing_plan.md.
#
# Verifier: `openssl dgst -sha256 -verify` (OpenSSL 3.0 manual, openssl-dgst(1)). ECDSA P-256 with SHA-256
# is FIPS-approved and runs in the host's own OpenSSL module.
#
# OVERRIDE (apt --allow-unauthenticated / dnf --nogpgcheck style): per invocation, never remembered.
# It covers ONE case only: the release publishes NO signed metadata at all (a branch, or a release before
# 0.7.0). Signed metadata that is present but invalid, a missing signature, an unreachable server, a hash
# mismatch or an unlisted file are refused with or without it.
#   * RELEASE_ALLOW_UNSIGNED=1   set by the --allow-unsigned flag of update-full and of the installer
#   * OPENTRANSCRIBE_ALLOW_UNSIGNED=<ref>   the release harness only: honoured for exactly that ref, so a
#     leftover export cannot cover another release. update-full ignores it.
#
# MODE: RELEASE_SIGNING_MODE is `verified` (signed list fetched and checked) or `unsigned` (override used
# for an unsigned ref). Anything else, including unset, is refused by every enforcement function below.
#
# Callers: release_signing_begin <ref> (sets the mode, returns 1 to refuse); per artifact
# release_signing_unlisted / release_signing_check_staged; then release_stage_commit (or _discard).

# Public keys that may sign a release, one PEM block per key (a `# label` line before a block is
# ignored). Add or remove keys with scripts/release/signing-keys.sh, never by hand: it keeps the
# installer's copy in step. Two keys here is a rotation window (see docs/design/update_signing_plan.md).
release_signing_keyring() {
    cat <<'OT_RELEASE_KEYRING'
# cosign.pub, fingerprint bc42333956c602c0a63596fe871e79ec81848b5ace274b8c01fdf8ad22129346
-----BEGIN PUBLIC KEY-----
MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEAuc52F5BTVLbVi9hkQTAkT3cIdFM
FfCH4UHvWpynis+XAOJMNEyUY0ItwRipe8/49R7wqdvzxBr+NSckDFpNLA==
-----END PUBLIC KEY-----
OT_RELEASE_KEYRING
}

# True when the override applies to ref $1.
release_signing_override_active() {
    [ "${RELEASE_ALLOW_UNSIGNED:-0}" = 1 ] || [ "${OPENTRANSCRIBE_ALLOW_UNSIGNED:-}" = "$1" ]
}

# Write the keyring into $1 as key1.pem, key2.pem, ...; prints how many.
release_signing_split_keyring() {
    release_signing_keyring | awk -v d="$1" '
        /-----BEGIN PUBLIC KEY-----/ { n++; f = sprintf("%s/key%d.pem", d, n); on = 1 }
        on { print > f }
        /-----END PUBLIC KEY-----/ { on = 0; close(f) }
        END { print n + 0 }'
}

release_sha256() {
    openssl dgst -sha256 "$1" 2>/dev/null | awk '{print $NF}'
}

# True when the signature $1/sums.sig verifies under some key file $1/key*.pem for the sums file $2.
release_signing_any_signature_valid() {
    local dir="$1" sums="$2" sig="$1/sums.sig" key out
    [ -s "$sig" ] || return 1
    for key in "$dir"/key*.pem; do
        [ -f "$key" ] || continue
        if out=$(openssl dgst -sha256 -verify "$key" -signature "$sig" "$sums" 2>/dev/null) &&
            [ "$out" = "Verified OK" ]; then
            return 0
        fi
    done
    return 1
}

# GET $1 into file $2 over https only; prints the HTTP status (000 when the transfer failed).
release_signing_get() {
    curl -sSL --proto '=https' --proto-redir '=https' --connect-timeout 10 --max-time 30 \
        --max-filesize 1048576 -o "$2" -w '%{http_code}' "$1" 2>/dev/null || true
}

# Does the work of release_signing_verify_ref inside scratch dir $1; sets RELEASE_SIGNED_SUMS.
# Returns 0 verified, 10 the release publishes no signed metadata, 1 anything else (refuse).
release_signing_verify_in_dir() {
    local dir="$1" ref="$2" base="$3" nkeys code

    code=$(release_signing_get "$base/release-artifacts.sums" "$dir/sums")
    case "$code" in
        404) return 10 ;;
        200) ;;
        *)
            echo -e "${RED:-}❌ Could not read the signed release metadata for '${ref}' (HTTP ${code}).${NC:-}" >&2
            echo -e "   Expected: $base/release-artifacts.sums" >&2
            return 1
            ;;
    esac
    nkeys=$(release_signing_split_keyring "$dir")
    if [ "${nkeys:-0}" -eq 0 ]; then
        echo -e "${RED:-}❌ This copy of the script embeds no release signing key, so it cannot verify anything.${NC:-}" >&2
        return 1
    fi
    code=$(release_signing_get "$base/release-artifacts.sums.sig" "$dir/sums.sig")
    if [ "$code" != 200 ]; then
        echo -e "${RED:-}❌ The release metadata for '${ref}' is published WITHOUT its signature (HTTP ${code}).${NC:-}" >&2
        return 1
    fi

    if ! release_signing_any_signature_valid "$dir" "$dir/sums"; then
        echo -e "${RED:-}❌ The signature on the release metadata for '${ref}' is INVALID.${NC:-}" >&2
        echo -e "   It does not verify under any key embedded in this script. Do not install; report it." >&2
        return 1
    fi

    if [ "$(head -n 1 "$dir/sums")" != "# opentranscribe-release-sums v1 ${ref}" ]; then
        echo -e "${RED:-}❌ The signed metadata does not describe '${ref}' (replayed from another release?).${NC:-}" >&2
        return 1
    fi

    RELEASE_SIGNED_SUMS=$(cat "$dir/sums")
    return 0
}

# Fetch and verify the signed sums for $1 (ref) from $2 (asset base URL). Sets RELEASE_SIGNED_SUMS.
# Same return codes as release_signing_verify_in_dir.
release_signing_verify_ref() {
    local ref="$1" base="$2" dir rc=0
    RELEASE_SIGNED_SUMS=""
    if ! command -v openssl >/dev/null 2>&1; then
        echo -e "${RED:-}❌ openssl is required to verify the release signature and was not found.${NC:-}" >&2
        return 1
    fi
    dir=$(mktemp -d "${TMPDIR:-/tmp}/ot-release-verify.XXXXXX") || return 1
    release_signing_verify_in_dir "$dir" "$ref" "$base" || rc=$?
    rm -rf "$dir"
    return "$rc"
}

release_signing_begin() {
    local ref="$1" base rc=0
    RELEASE_SIGNING_MODE=""
    RELEASE_SIGNED_SUMS=""
    base="${OPENTRANSCRIBE_RELEASE_ASSET_BASE:-https://github.com/attevon-llc/OpenTranscribe/releases/download/${ref//\//%2F}}"
    echo -e "${BLUE:-}🔐 Verifying the release signature for ${ref}...${NC:-}"
    release_signing_verify_ref "$ref" "$base" || rc=$?
    if [ "$rc" -eq 0 ]; then
        RELEASE_SIGNING_MODE=verified
        echo -e "  ${GREEN:-}✓${NC:-} signature verified"
        return 0
    fi
    if [ "$rc" -eq 10 ]; then
        if release_signing_override_active "$ref"; then
            RELEASE_SIGNING_MODE=unsigned
            echo -e "${YELLOW:-}⚠️  '${ref}' publishes no signed metadata; --allow-unsigned: its files are NOT verified.${NC:-}" >&2
            return 0
        fi
        echo -e "${RED:-}❌ No signed release metadata is published for '${ref}'.${NC:-}" >&2
        echo -e "   Branches and releases older than v0.7.0 are not signed." >&2
        echo -e "${YELLOW:-}   To accept the risk for this run only: --allow-unsigned.${NC:-}" >&2
    fi
    return 1
}

# The signed SHA-256 for manifest path $1, or nothing.
release_signing_expected_hash() {
    RS_PATH="$1" awk '$1 !~ /^#/ && $2 == ENVIRON["RS_PATH"] { print $1; exit }' <<<"$RELEASE_SIGNED_SUMS"
}

# Compare staged file $1 with the signed hash of manifest path $2.
# Returns 0 match, 1 mismatch, 2 the path is not in the signed list.
release_signing_check_file() {
    local expected actual
    expected=$(release_signing_expected_hash "$2")
    [ -n "$expected" ] || return 2
    actual=$(release_sha256 "$1")
    [ "$actual" = "$expected" ] || return 1
    return 0
}

# Enforcement point for the download loops. Fails CLOSED: only `unsigned` (a deliberate override for an
# unsigned ref) and `verified` pass; an unset or unknown mode means nobody called release_signing_begin.
# Refuses (returns 1, message printed) staged file $1 unless it matches the signed line for path $2.
release_signing_check_staged() {
    local rc=0
    case "${RELEASE_SIGNING_MODE:-}" in
        unsigned) return 0 ;;
        verified) ;;
        *)
            echo -e "  ${RED:-}✗${NC:-} $2: release verification was not initialised, refusing it" >&2
            return 1
            ;;
    esac
    release_signing_check_file "$1" "$2" || rc=$?
    case "$rc" in
        0) return 0 ;;
        1) echo -e "  ${RED:-}✗${NC:-} $2 does not match the signed release hash, refusing it" ;;
        *) echo -e "  ${RED:-}✗${NC:-} $2 is not in the signed release file list, refusing it" ;;
    esac
    return 1
}

# True when path $1 must not be fetched: verified mode and the signed list has no entry for it, or the
# mode is not one this file sets (fails closed).
release_signing_unlisted() {
    case "${RELEASE_SIGNING_MODE:-}" in
        unsigned) return 1 ;;
        verified) [ -z "$(release_signing_expected_hash "$1")" ] ;;
        *) return 0 ;;
    esac
}

# Two-phase install: every artifact is staged as <path>.new and verified first; nothing replaces a live
# file until release_stage_commit, so a failure leaves the previous install exactly as it was.
RELEASE_STAGED=()

# Record that <path>.new is staged ($1 path, $2 manifest flags).
release_stage_add() {
    RELEASE_STAGED+=("$1|$2")
}

# Delete every staged file; nothing was installed.
release_stage_discard() {
    local entry
    for entry in ${RELEASE_STAGED[@]+"${RELEASE_STAGED[@]}"}; do
        rm -f "${entry%%|*}.new"
    done
    RELEASE_STAGED=()
}

# Replace the live files with the staged ones (a rename each, on the same filesystem).
release_stage_commit() {
    local entry path
    for entry in ${RELEASE_STAGED[@]+"${RELEASE_STAGED[@]}"}; do
        path="${entry%%|*}"
        case ",${entry#*|}," in *,exec,*) chmod +x "$path.new" ;; esac
        mv -f "$path.new" "$path"
    done
    RELEASE_STAGED=()
}
# --- END release-verify ---

# Fetch release-manifest.txt for the pinned ref ($1) from $2 (raw base URL); sets MANIFEST_BORROWED=1 when the list had to come from the default branch.
fetch_release_manifest() {
    local branch="$1" github_raw="$2"
    # The manifest itself is required. Guessing the file list is the bug this replaced,
    # so refuse to install rather than fall back to an assumed set.
    #
    # WHY THERE IS A FALLBACK REF (issue #683)
    #
    # This installer is served from the default branch, but installs whatever
    # resolve_install_ref() picks — the latest published GitHub Release. Those are two
    # different refs, and release-manifest.txt was added AFTER the newest release at the
    # time. So the current installer asked an older tag for a file that tag had never
    # heard of, 404ed, and correctly-but-fatally refused: 100% of fresh installs died
    # for 22 days.
    #
    # A release that ships its own manifest describes itself best, so that is still
    # preferred. Only when the pinned ref predates the manifest do we borrow the list
    # from the default branch. The ARTIFACTS are always fetched from the pinned ref
    # ($github_raw) either way — only the file *list* falls back, so this cannot
    # reintroduce an unpinned install.
    #
    # issue #723: a borrowed manifest is NEWER than the tag it is being applied to, so
    # it can list a REQUIRED entry the tag genuinely never shipped (e.g. NOTICE, added
    # required in 91128ecb the same day this was found). The `optional` flag alone does
    # not absorb that skew — it only helps entries someone remembered to mark, and a
    # required-on-principle file like NOTICE is deliberately never marked optional. So
    # when the manifest had to be borrowed, a download failure for ANY entry is treated
    # as "this tag predates the file" and skipped, never fatal — the tag's own manifest
    # (the normal, non-borrowed case) is still enforced at full strictness.
    MANIFEST_BORROWED=0
    if ! curl -fsSL --connect-timeout 10 --max-time 30 \
        "$github_raw/release-manifest.txt" -o release-manifest.txt.new; then
        rm -f release-manifest.txt.new

        local default_branch
        default_branch=$(resolve_default_branch)

        # A signed release carries its own manifest in the signed list, so a missing one is a failure,
        # never a reason to take an unsigned list from another branch.
        if [ "${RELEASE_SIGNING_MODE:-}" = unsigned ] && [ -n "$default_branch" ] && [ "$default_branch" != "$branch" ] &&
            curl -fsSL --connect-timeout 10 --max-time 30 \
                "https://raw.githubusercontent.com/attevon-llc/OpenTranscribe/${default_branch}/release-manifest.txt" \
                -o release-manifest.txt.new; then
            MANIFEST_BORROWED=1
            echo -e "  ${YELLOW}⚠️${NC}  ${branch} predates release-manifest.txt — using the file list from '${default_branch}'."
            echo "     Deployment files are still downloaded from ${branch}; files that release"
            echo "     does not have are skipped, whether or not the manifest marks them optional."
        else
            rm -f release-manifest.txt.new
            echo -e "${RED}❌ Failed to download release-manifest.txt from ${branch}${NC}"
            echo "Refusing to install from an unknown artifact list."
            echo "Alternative: You can manually download from: $github_raw/release-manifest.txt"
            exit 1
        fi
    fi
    if ! release_signing_check_staged release-manifest.txt.new release-manifest.txt; then
        rm -f release-manifest.txt.new
        exit 1
    fi
    # Stays staged: it replaces the live manifest together with the artifacts, never before them.
    release_stage_add release-manifest.txt ""
}

# Stage one manifest artifact (<path>.new, verified) with retries, then report it. Nothing live is replaced
# until download_release_manifest_artifacts commits them all. A REQUIRED failure sets MANIFEST_INSTALL_FAILED=1.
# Plain statement for the caller (never an `if` condition), so `set -e` stays active inside.
download_manifest_artifact() {
    local artifact_path="$1" artifact_flags="$2" github_raw="$3" branch="$4"
    local max_retries=3 artifact_dir retry_count downloaded
    artifact_dir=$(dirname "$artifact_path")
    [ "$artifact_dir" = "." ] || mkdir -p "$artifact_dir"

    retry_count=0
    downloaded=0
    while [ $retry_count -lt $max_retries ]; do
        # Stage to .new so a failed attempt never truncates a good file.
        # Verified mode: the signed list decides what exists. An unlisted path is never fetched; a
        # listed one whose bytes differ from the signed hash is fatal even when optional.
        if release_signing_unlisted "$artifact_path"; then
            echo -e "  ${YELLOW}ℹ${NC}  $artifact_path is not in the signed release file list"
            break
        fi
        if curl -fsSL --connect-timeout 10 --max-time 30 \
            "$github_raw/$artifact_path" -o "${artifact_path}.new" &&
            [ -s "${artifact_path}.new" ]; then
            if ! release_signing_check_staged "${artifact_path}.new" "$artifact_path"; then
                rm -f "${artifact_path}.new"
                MANIFEST_INSTALL_FAILED=1
                return 0
            fi
            release_stage_add "$artifact_path" "$artifact_flags"
            echo -e "  ${GREEN}✓${NC} $artifact_path"
            downloaded=1
            break
        fi
        rm -f "${artifact_path}.new"
        retry_count=$((retry_count + 1))
        if [ $retry_count -lt $max_retries ]; then
            sleep 2
        fi
    done

    if [ "$downloaded" -eq 0 ]; then
        case ",$artifact_flags," in
            *,optional,*)
                echo -e "  ${YELLOW}⚠️${NC}  $artifact_path (optional, not in this release)"
                ;;
            *)
                if [ "$MANIFEST_BORROWED" -eq 1 ]; then
                    echo -e "  ${YELLOW}⚠️${NC}  $artifact_path (required by a newer manifest, but ${branch} predates it — skipped)"
                else
                    echo -e "  ${RED}✗${NC}  $artifact_path (REQUIRED — download failed)"
                    MANIFEST_INSTALL_FAILED=1
                fi
                ;;
        esac
    fi
}

download_release_manifest_artifacts() {
    echo "✓ Downloading deployment files listed in release-manifest.txt..."

    local branch="${OPENTRANSCRIBE_BRANCH:-master}"
    # URL-encode the branch name (replace / with %2F)
    local encoded_branch
    encoded_branch="${branch//\//%2F}"
    local github_raw="https://raw.githubusercontent.com/attevon-llc/OpenTranscribe/${encoded_branch}"

    # Fail closed: nothing is downloaded until the signed file list for this ref verifies.
    release_signing_begin "$branch" || exit 1

    fetch_release_manifest "$branch" "$github_raw"

    MANIFEST_INSTALL_FAILED=0
    local manifest_line artifact_path artifact_flags
    while IFS= read -r manifest_line || [ -n "$manifest_line" ]; do
        # Strip comments and blanks.
        case "$manifest_line" in '' | '#'*) continue ;; esac

        artifact_path=$(printf '%s' "$manifest_line" | cut -f1 | tr -d '[:space:]')
        artifact_flags=$(printf '%s' "$manifest_line" | cut -s -f2)
        [ -n "$artifact_path" ] || continue

        # preserve = user-owned data; never clobber an existing copy.
        case ",$artifact_flags," in
            *,preserve,*)
                if [ -f "$artifact_path" ]; then
                    echo "  ↷ $artifact_path (preserved)"
                    continue
                fi
                ;;
        esac

        download_manifest_artifact "$artifact_path" "$artifact_flags" "$github_raw" "$branch"
    done <release-manifest.txt.new

    if [ "$MANIFEST_INSTALL_FAILED" -ne 0 ]; then
        release_stage_discard
        echo ""
        echo -e "${RED}❌ One or more required deployment files failed to download or verify.${NC}"
        echo "Nothing was installed. Please check your internet connection and try again."
        exit 1
    fi
    release_stage_commit
    # The baseline update-full compares against to refuse a rollback to an older signed release.
    if [ "${RELEASE_SIGNING_MODE:-}" = verified ]; then printf '%s\n' "$branch" > .opentranscribe-release; fi

    echo "✓ All deployment files downloaded"
}

validate_downloaded_files() {
    echo -e "${BLUE}🔍 Validating downloaded files...${NC}"

    # Note: Database schema is managed by Alembic migrations on backend startup.
    # No init_db.sql validation needed.

    # Validate docker-compose files exist
    if [ ! -f "docker-compose.yml" ]; then
        echo -e "${RED}❌ docker-compose.yml file not found${NC}"
        return 1
    fi

    if [ ! -f "docker-compose.prod.yml" ]; then
        echo -e "${RED}❌ docker-compose.prod.yml file not found${NC}"
        return 1
    fi

    # Check for essential services in base file
    if ! grep -q "services:" docker-compose.yml; then
        echo -e "${RED}❌ docker-compose.yml appears invalid (no 'services:' section)${NC}"
        return 1
    fi

    if ! grep -q "backend:" docker-compose.yml || ! grep -q "frontend:" docker-compose.yml; then
        echo -e "${RED}❌ docker-compose.yml missing essential services${NC}"
        return 1
    fi

    echo "✓ docker-compose.yml and docker-compose.prod.yml validated"
    echo "  (Full configuration validation will occur after .env file creation)"
    echo "✓ All downloaded files validated successfully"
    return 0
}

# ===== .env creation and hardware settings =====

# Run one in-place sed expression on .env. BSD sed (macOS) needs the suffix glued to -i and
# GNU sed accepts it, so a suffix is the only portable form. It is unique to this process so
# removing it can never delete a .env.bak the operator keeps there on purpose.
_sed_env_inplace() {
    local suffix=".ot-sed.$$"
    sed -i"$suffix" "$1" .env && rm -f ".env$suffix"
}

# Replace the value of an existing, uncommented KEY= line. Anchored on purpose: an
# unanchored `BATCH_SIZE=.*` also rewrote SEARCH_BULK_BATCH_SIZE, DIARIZATION_BATCH_SIZE and
# GPU_DEFAULT_BATCH_SIZE, and `GPU_DEVICE_ID=.*` rewrote REDACTION_GPU_DEVICE_ID.
# The value is escaped for the sed replacement ( \ & | ).
_replace_env_value() {
    local key="$1" val="$2" esc
    esc=$(printf '%s' "$val" | sed 's/[\\&|]/\\&/g')
    _sed_env_inplace "s|^${key}=.*|${key}=${esc}|"
}

# Append a line to .env, first terminating a last line that has no newline (otherwise the
# new key is glued onto the previous value).
_append_env_line() {
    if [ -s .env ] && [ -n "$(tail -c1 .env)" ]; then
        printf '\n' >> .env
    fi
    printf '%s\n' "$1" >> .env
}

# Update an existing KEY= line in .env, or append KEY=VALUE if missing.
_upsert_env() {
    local key="$1" val="$2"
    if grep -q "^${key}=" .env 2>/dev/null; then
        _replace_env_value "$key" "$val"
    else
        _append_env_line "${key}=${val}"
    fi
}

# FRONTEND_BIND_HOST (issue #1332): the plain-HTTP port's host address. A non-empty value
# already in .env is an earlier choice and is kept on a re-run.
_set_frontend_bind_host() {
    grep -qE '^FRONTEND_BIND_HOST=.+' .env 2>/dev/null || _upsert_env FRONTEND_BIND_HOST "$1"
}

# The engine's internal secret is a FILE, not a .env value (docker-compose.engine.yml mounts it as
# a compose secret): 32 random bytes as hex, mode 0600, created once and never printed.
# scripts/lib/engine-overlay.sh does the same for a git checkout; this script is fetched and run
# on its own, so it carries its own copy.
_create_engine_secret() {
    [ -s secrets/ot_engine_internal_secret ] && return 0
    mkdir -p secrets
    ( umask 077; head -c 32 /dev/urandom | od -An -v -tx1 | tr -d ' \n' > secrets/ot_engine_internal_secret )
}

# Create .env from template and write all auto-generated credentials immediately.
# Called only on a fresh install (no existing .env).
_create_initial_env() {
    cp .env.example .env
    # BEFORE the sed block below writes nine secrets into it (issue #857) — a fresh
    # `cp` inherits the umask (0644 on a default host), and the sed backup copy made by
    # _sed_env_inplace is created at the same mode for the duration of each call.
    ensure_env_permissions .env
    _create_engine_secret

    _replace_env_value POSTGRES_PASSWORD "$POSTGRES_PASSWORD"
    _replace_env_value MINIO_ROOT_PASSWORD "$MINIO_ROOT_PASSWORD"
    _replace_env_value JWT_SECRET_KEY "$JWT_SECRET"
    _replace_env_value ENCRYPTION_KEY "$ENCRYPTION_KEY"
    _replace_env_value REDIS_PASSWORD "$REDIS_PASSWORD"
    _replace_env_value OPENSEARCH_PASSWORD "$OPENSEARCH_PASSWORD"
    _replace_env_value OPENSEARCH_ADMIN_PASSWORD "$OPENSEARCH_ADMIN_PASSWORD"
    _replace_env_value FLOWER_PASSWORD "$FLOWER_PASSWORD"
    _replace_env_value MINIO_KMS_SECRET_KEY "$MINIO_KMS_KEY"
    _replace_env_value BATCH_SIZE "$BATCH_SIZE"
    _replace_env_value COMPUTE_TYPE "$COMPUTE_TYPE"
    _replace_env_value MODEL_CACHE_DIR "${MODEL_CACHE_DIR:-./models}"

    # Pin the image tag this install was built against. Compose reads
    # ${OT_IMAGE_TAG:-latest}, so writing it here is what makes `docker compose
    # pull` fetch this exact release instead of whatever :latest happens to be.
    # `./opentranscribe.sh update --version vX.Y.Z` rewrites this line, which is
    # also how a rollback works.
    if grep -q '^# *OT_IMAGE_TAG=' .env; then
        _sed_env_inplace "s|^# *OT_IMAGE_TAG=.*|OT_IMAGE_TAG=${OT_IMAGE_TAG:-latest}|"
    else
        _upsert_env OT_IMAGE_TAG "${OT_IMAGE_TAG:-latest}"
    fi

    # A local VERSION file so `./opentranscribe.sh version` can answer even when
    # the stack is down and the images carry no labels.
    echo "${OT_IMAGE_TAG:-latest}" > VERSION

    print_success ".env created with secure credentials (pinned to ${OT_IMAGE_TAG:-latest})"
}

# Write (or re-write) hardware-detected values to .env.
# Safe to call on both fresh installs and re-runs.
_write_hardware_settings() {
    case "$DETECTED_DEVICE" in
        "cuda")
            _upsert_env USE_GPU true
            _upsert_env GPU_DEVICE_ID "${GPU_DEVICE_ID:-0}"
            _upsert_env TORCH_DEVICE cuda
            ;;
        "mps")
            _upsert_env USE_GPU false
            _upsert_env TORCH_DEVICE mps
            ;;
        "cpu")
            _upsert_env USE_GPU false
            _upsert_env TORCH_DEVICE cpu
            ;;
    esac

    _upsert_env "DETECTED_DEVICE" "${DETECTED_DEVICE}"
    _upsert_env "USE_NVIDIA_RUNTIME" "${USE_GPU_RUNTIME}"
    # Stored so that opentranscribe.sh honours a --cpu install on every later start or
    # restart: when FORCE_CPU_MODE is "true" it loads no GPU overlay, even on a host whose
    # Docker has the nvidia runtime.
    _upsert_env "FORCE_CPU_MODE" "${FORCE_CPU}"

    # DEPLOYMENT_MODE: which backend IMAGE this install runs. Only written when --lite was
    # asked for, so an ordinary install keeps whatever .env.example ships ("full") and an
    # existing install is never silently switched by a re-run.
    #
    # This is the same exact string backend/app/services/asr/factory.py compares against
    # ("lite", lower-cased) to refuse a local-ASR request with a clear error. Keying the
    # overlay selection and the ASR guard off ONE value is deliberate: they cannot diverge
    # into a stack running the lite image while the code believes a local model is available.
    if [[ "$LITE_MODE" == "true" ]]; then
        _upsert_env "DEPLOYMENT_MODE" "lite"
    fi

    echo "✓ Environment configured for $DETECTED_DEVICE with $COMPUTE_TYPE precision"
}

# Global: distinguishes a brand-new install (no prior .env) from a re-run.
_FRESH_INSTALL="false"

# Generate every secret (openssl, then python3, then /dev/urandom) into the globals _create_initial_env writes to .env.
generate_credentials() {
    if command -v openssl &> /dev/null; then
        POSTGRES_PASSWORD=$(openssl rand -hex 32)
        MINIO_ROOT_PASSWORD=$(openssl rand -hex 32)
        JWT_SECRET=$(openssl rand -hex 64)
        # ENCRYPTION_KEY: arbitrary high-entropy string used as PBKDF2 master key material; format is not parsed.
        ENCRYPTION_KEY="opentranscribe_$(openssl rand -base64 48)"
        REDIS_PASSWORD=$(openssl rand -hex 32)
        OPENSEARCH_PASSWORD=$(openssl rand -hex 32)
        # OPENSEARCH_ADMIN_PASSWORD: only used when OPENSEARCH_SECURITY_ENABLED=true.
        # OpenSearch enforces password complexity (upper+lower+digit+special, >=8);
        # append "Aa1!" to the random base to guarantee all four character classes.
        OPENSEARCH_ADMIN_PASSWORD="$(openssl rand -base64 24)Aa1!"
        FLOWER_PASSWORD=$(openssl rand -hex 16)
        MINIO_KMS_KEY="opentranscribe-key:$(openssl rand -base64 32)"
    elif command -v python3 &> /dev/null; then
        POSTGRES_PASSWORD=$(python3 -c "import secrets; print(secrets.token_hex(32))")
        MINIO_ROOT_PASSWORD=$(python3 -c "import secrets; print(secrets.token_hex(32))")
        JWT_SECRET=$(python3 -c "import secrets; print(secrets.token_hex(64))")
        ENCRYPTION_KEY=$(python3 -c "import secrets, base64; print('opentranscribe_' + base64.b64encode(secrets.token_bytes(48)).decode())")
        REDIS_PASSWORD=$(python3 -c "import secrets; print(secrets.token_hex(32))")
        OPENSEARCH_PASSWORD=$(python3 -c "import secrets; print(secrets.token_hex(32))")
        # OPENSEARCH_ADMIN_PASSWORD: only used when OPENSEARCH_SECURITY_ENABLED=true.
        # Complexity-satisfying (upper+lower+digit+special) for OpenSearch's bootstrap check.
        OPENSEARCH_ADMIN_PASSWORD=$(python3 -c "import secrets, base64; print(base64.b64encode(secrets.token_bytes(18)).decode() + 'Aa1!')")
        FLOWER_PASSWORD=$(python3 -c "import secrets; print(secrets.token_hex(16))")
        MINIO_KMS_KEY=$(python3 -c "import secrets, base64; print('opentranscribe-key:' + base64.b64encode(secrets.token_bytes(32)).decode())")
    elif [[ -r /dev/urandom ]]; then
        # /dev/urandom fallback - cryptographically secure, needs only coreutils
        POSTGRES_PASSWORD=$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')
        MINIO_ROOT_PASSWORD=$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')
        JWT_SECRET=$(head -c 64 /dev/urandom | od -An -tx1 | tr -d ' \n')
        # ENCRYPTION_KEY: arbitrary high-entropy string used as PBKDF2 master key material; format is not parsed.
        ENCRYPTION_KEY="opentranscribe_$(head -c 48 /dev/urandom | base64 | tr -d '\n')"
        REDIS_PASSWORD=$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')
        OPENSEARCH_PASSWORD=$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')
        # OPENSEARCH_ADMIN_PASSWORD: only used when OPENSEARCH_SECURITY_ENABLED=true.
        # Complexity-satisfying (upper+lower+digit+special) for OpenSearch's bootstrap check.
        OPENSEARCH_ADMIN_PASSWORD="$(head -c 18 /dev/urandom | base64 | tr -d '\n')Aa1!"
        FLOWER_PASSWORD=$(head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \n')
        MINIO_KMS_KEY="opentranscribe-key:$(head -c 32 /dev/urandom | base64 | tr -d '\n')"
    else
        # Never fall back to predictable secrets - timestamp/$RANDOM-derived keys are brute-forceable
        print_error "Cannot generate secure credentials: openssl, python3, or /dev/urandom is required."
        echo "   Install openssl (e.g. 'apt install openssl' or 'brew install openssl') and re-run setup."
        exit 1
    fi
}

configure_environment() {
    echo -e "${BLUE}⚙️  Configuring environment...${NC}"

    if [ ! -f .env ]; then
        _FRESH_INSTALL="true"

        # Generate all secure secrets using openssl or python3 fallback
        echo "🔒 Generating secure credentials..."

        generate_credentials

        print_success "Secure credentials generated (64-char JWT/encryption, 32-char passwords)"

        # Write .env immediately so progress is saved even if the script is interrupted
        _create_initial_env
    else
        echo "ℹ️  Existing .env found - checking for missing configuration..."
    fi

    # Prompt functions self-guard: each reads .env and skips if already set
    prompt_huggingface_token
    select_whisper_model
    select_opensearch_models
    select_gpu_device
    configure_llm_settings

    # Always re-write hardware settings (device may have changed since initial setup)
    _write_hardware_settings
}

# Persist NGINX_SERVER_NAME in .env (update a live or commented entry, else append).
# $1 must already have passed ot_is_valid_hostname: it is spliced into a sed replacement.
write_nginx_server_name_to_env() {
    local name="$1"
    [ -f .env ] || return 0
    if grep -qE "^#*[[:space:]]*NGINX_SERVER_NAME=" .env; then
        _sed_env_inplace "s|^#*[[:space:]]*NGINX_SERVER_NAME=.*|NGINX_SERVER_NAME=$name|"
    else
        _append_env_line ""
        _append_env_line "# HTTPS/SSL Configuration"
        _append_env_line "NGINX_SERVER_NAME=$name"
    fi
    _set_frontend_bind_host 127.0.0.1  # nginx is the front door; plain HTTP stays local
    # Unconditional, not just on the fresh-install path (issue #857): a re-run
    # against a pre-existing .env that predates this fix, or one created by a
    # different path, is not guaranteed to already be owner-only.
    ensure_env_permissions .env
    echo "✓ Updated .env with NGINX_SERVER_NAME=$name"
}

# ===== interactive prompts =====

# Unattended mode: take HUGGINGFACE_TOKEN from the environment and persist it to .env.
hf_token_unattended() {
    if [[ -n "${HUGGINGFACE_TOKEN:-}" ]]; then
        ot_log_unattended "Using HUGGINGFACE_TOKEN from environment"
    else
        ot_log_unattended "HUGGINGFACE_TOKEN not set; continuing without it"
        HUGGINGFACE_TOKEN=""
    fi
    # PERSIST IT. This early return used to skip the only line that writes the
    # token to .env (in the interactive branch below), so an unattended install
    # kept the token in a shell variable and wrote HUGGINGFACE_TOKEN= empty.
    # The containers therefore never saw it, PyAnnote's gated models answered
    # 401, and EVERY transcription failed on a stack that otherwise looked
    # healthy. Diarization is not optional: the pipeline cannot complete
    # without it.
    if [[ -n "$HUGGINGFACE_TOKEN" && -f .env ]]; then
        _replace_env_value HUGGINGFACE_TOKEN "$HUGGINGFACE_TOKEN"
        ot_log_unattended "HUGGINGFACE_TOKEN written to .env"
    fi
}

# Explain why the HuggingFace token and the gated-model agreement are needed.
print_hf_token_instructions() {
    echo -e "${YELLOW}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
    echo -e "${YELLOW}🤗 HuggingFace Token Configuration${NC}"
    echo -e "${YELLOW}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
    echo ""
    echo -e "${RED}⚠️  IMPORTANT: Token + Model Agreements REQUIRED!${NC}"
    echo ""
    echo "Without this token:"
    echo "  • Transcription will work normally"
    echo "  • Speaker diarization (who said what) will NOT work"
    echo "  • Models cannot be pre-downloaded (will download on first use)"
    echo ""
    echo -e "${CYAN}Step 1: Get your FREE HuggingFace token${NC}"
    echo "  1. Visit: https://huggingface.co/settings/tokens"
    echo "  2. Click 'New token'"
    echo "  3. Give it a name (e.g., 'OpenTranscribe')"
    echo "  4. Select 'Read' permissions"
    echo "  5. Copy the token"
    echo ""
    echo -e "${CYAN}Step 2: Accept the gated model agreement (CRITICAL!)${NC}"
    echo -e "  ${RED}You MUST accept this agreement or downloads will fail!${NC}"
    echo ""
    echo "  Speaker Diarization Model (the only repo OpenTranscribe gates on):"
    echo "     https://huggingface.co/pyannote/speaker-diarization-community-1"
    echo -e "     ${GREEN}→ Click 'Agree and access repository'${NC}"
    echo ""
    echo -e "${YELLOW}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
    echo ""

    # Ask if they want to enter token now
}

# Read the token silently, normalise it, report its shape and write it to .env.
read_hf_token_input() {
    # Prompt for token
    echo "Please enter your HuggingFace token:"
    echo "(Token will be hidden for security)"
    read -r -s HUGGINGFACE_TOKEN </dev/tty
    echo

    # Strip any 'HUGGINGFACE_TOKEN=' prefix if user pasted it
    HUGGINGFACE_TOKEN="${HUGGINGFACE_TOKEN#HUGGINGFACE_TOKEN=}"

    # Validate token format (basic check - should start with hf_)
    if [[ -z "$HUGGINGFACE_TOKEN" ]]; then
        print_warning "No token entered - you can add it later in .env file"
        HUGGINGFACE_TOKEN=""
    elif [[ ! "$HUGGINGFACE_TOKEN" =~ ^hf_ ]]; then
        print_warning "Token doesn't start with 'hf_' - this may not be valid"
        echo "Using it anyway, but verify it's correct."
        echo ""
    else
        print_success "HuggingFace token configured!"
        echo ""
    fi

    # Write token immediately so it's saved even if the script is interrupted later
    if [ -f .env ]; then
        _replace_env_value HUGGINGFACE_TOKEN "$HUGGINGFACE_TOKEN"
    fi
}

prompt_huggingface_token() {
    # Unattended mode: use HUGGINGFACE_TOKEN from environment (or leave empty)
    if is_unattended; then
        hf_token_unattended
        return 0
    fi

    # Re-run guard: skip if a valid token is already saved in .env
    local _existing_token
    _existing_token=$(grep '^HUGGINGFACE_TOKEN=' .env 2>/dev/null | cut -d= -f2-)
    if [[ "$_existing_token" =~ ^hf_ ]]; then
        HUGGINGFACE_TOKEN="$_existing_token"
        echo "✓ HuggingFace token already configured"
        return 0
    fi

    echo ""
    print_hf_token_instructions
    read -p "Do you have a HuggingFace token to enter now? (Y/n) " -n 1 -r </dev/tty
    echo
    echo

    if [[ $REPLY =~ ^[Nn]$ ]]; then
        print_warning "Skipping HuggingFace token - you can add it later"
        echo "To add later:"
        echo "  1. Edit: $PROJECT_DIR/.env"
        echo "  2. Set: HUGGINGFACE_TOKEN=your_token_here"
        echo "  3. Restart: cd $PROJECT_DIR && ./opentranscribe.sh restart"
        echo ""
        HUGGINGFACE_TOKEN=""
        return 0
    fi

    read_hf_token_input
}

# Pick the recommended Whisper model for the detected hardware.
# Assigns RECOMMENDED_MODEL / RECOMMENDATION_REASON, which the caller declares `local` (bash dynamic scope).
recommend_whisper_model() {
    case "$DETECTED_DEVICE" in
        "cuda")
            # Try to detect GPU memory for better model selection
            if command -v nvidia-smi &> /dev/null; then
                GPU_MEMORY=$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits -i "${GPU_DEVICE_ID:-0}")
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
            else
                # Fallback if nvidia-smi fails
                RECOMMENDED_MODEL="large-v3-turbo"
                RECOMMENDATION_REASON="CUDA detected - fast default with excellent accuracy"
            fi
            ;;
        "mps")
            RECOMMENDED_MODEL="small"
            RECOMMENDATION_REASON="Apple Silicon detected - optimized for CPU/MPS processing"
            ;;
        "cpu")
            RECOMMENDED_MODEL="base"
            RECOMMENDATION_REASON="CPU processing - fastest option"
            ;;
    esac

    # Display recommendation
}

print_whisper_model_table() {
    local RECOMMENDED_MODEL="$1" RECOMMENDATION_REASON="$2"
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
    echo "Note: Larger models provide better accuracy but require more memory"
    echo "      and processing time. You can change this later in the .env file."
    echo ""
}

# Ask until the answer is a valid model name (Enter takes the recommendation); sets WHISPER_MODEL.
choose_whisper_model() {
    local RECOMMENDED_MODEL="$1" user_model
    while true; do
        read -r -p "Select model (tiny/base/small/medium/large-v2/large-v3/large-v3-turbo) [${RECOMMENDED_MODEL}]: " user_model </dev/tty

        # Use recommended if user just presses Enter
        if [ -z "$user_model" ]; then
            WHISPER_MODEL="$RECOMMENDED_MODEL"
            break
        fi

        # Validate input
        case "$user_model" in
            tiny|base|small|medium|large-v1|large-v2|large-v3|large-v3-turbo)
                WHISPER_MODEL="$user_model"
                break
                ;;
            *)
                echo -e "${RED}Invalid model. Please choose: tiny, base, small, medium, large-v2, large-v3, or large-v3-turbo${NC}"
                ;;
        esac
    done
}

select_whisper_model() {
    # Re-run guard: skip if already configured in .env (only on re-runs, not fresh installs
    # where the template default "large-v3-turbo" would falsely match)
    if [[ "$_FRESH_INSTALL" == "false" ]]; then
        local _existing_model
        _existing_model=$(grep '^WHISPER_MODEL=' .env 2>/dev/null | cut -d= -f2-)
        if [[ -n "$_existing_model" ]]; then
            WHISPER_MODEL="$_existing_model"
            echo "✓ Whisper model already configured: $WHISPER_MODEL"
            return 0
        fi
    fi

    echo -e "${YELLOW}🎤 Selecting Whisper Model based on hardware...${NC}"
    echo ""

    # Auto-select optimal model based on hardware with GPU memory detection
    local RECOMMENDED_MODEL=""
    local RECOMMENDATION_REASON=""

    recommend_whisper_model
    print_whisper_model_table "$RECOMMENDED_MODEL" "$RECOMMENDATION_REASON"

    # Unattended: honor WHISPER_MODEL env var if set, else use recommended
    if is_unattended; then
        if [[ -n "${WHISPER_MODEL:-}" ]]; then
            ot_log_unattended "Using WHISPER_MODEL=${WHISPER_MODEL} from environment"
        else
            WHISPER_MODEL="$RECOMMENDED_MODEL"
            ot_log_unattended "WHISPER_MODEL defaulted to ${WHISPER_MODEL}"
        fi
    else
        # Prompt user for model selection
        choose_whisper_model "$RECOMMENDED_MODEL"
    fi

    echo ""
    echo -e "${GREEN}✓ Selected model: ${WHISPER_MODEL}${NC}"
    if [ "$WHISPER_MODEL" != "$RECOMMENDED_MODEL" ]; then
        echo -e "${YELLOW}  Note: You selected a different model than recommended${NC}"
    fi
    echo ""

    # Write immediately so the selection is saved even if the script is interrupted
    if [ -f .env ]; then
        _replace_env_value WHISPER_MODEL "$WHISPER_MODEL"
    fi
}

# Show the neural search model tiers and the quality-level menu.
print_opensearch_model_menu() {
    local RECOMMENDED_MODEL="$1" RECOMMENDATION_REASON="$2"
    # Display available models
    echo -e "${BLUE}Available Neural Search Models (for semantic/vector search):${NC}"
    echo ""
    echo "Quality Tier       Model                    Dims  Size   Languages    Use Case"
    echo "───────────────────────────────────────────────────────────────────────────────────────────────────"
    echo "FAST (Default)     all-MiniLM-L6-v2         384   80MB   English      Fast baseline, keyword-heavy"
    echo "FAST (Multi)       multilingual-MiniLM      384   420MB  50+ langs    Fast multilingual"
    echo "BALANCED           all-mpnet-base-v2        768   420MB  English      Better semantic understanding"
    echo "BALANCED (Multi)   multilingual-mpnet       768   1.1GB  50+ langs    Quality multilingual"
    echo "BEST               all-distilroberta-v1     768   290MB  English      Best retrieval quality"
    echo "BEST (Multi)       multilingual-cased       512   480MB  15 langs     Best for common languages"
    echo ""
    echo -e "${GREEN}Recommendation: ${RECOMMENDED_MODEL}${NC}"
    echo "  Reason: ${RECOMMENDATION_REASON}"
    echo ""
    echo "Note: Higher quality models provide better semantic search but are larger."
    echo "      You can change this later via Admin UI (Settings → Search → Model)."
    echo ""

    # Simplified options
    echo "Select model quality level:"
    echo "  1) fast         - all-MiniLM-L6-v2 (80MB, English only) [DEFAULT]"
    echo "  2) balanced     - all-mpnet-base-v2 (420MB, English, better quality)"
    echo "  3) best         - all-distilroberta-v1 (290MB, English, highest quality)"
    echo "  4) multilingual-fast      - paraphrase-multilingual-MiniLM-L12-v2 (420MB, 50+ langs)"
    echo "  5) retrieval    - multi-qa-MiniLM-L6-cos-v1 (80MB, English, search-tuned)"
    echo "  6) multilingual-best      - distiluse-base-multilingual-cased-v1 (480MB, 15 langs)"
    echo "  7) all-models   - Download all 6 models (~2.6GB total, complete offline support)"
    echo "  8) skip         - Don't download now (download on first use)"
    echo ""
}

# Ask for a quality level until the answer is valid; sets OPENSEARCH_MODELS / OPENSEARCH_NEURAL_MODEL.
# Choosing "skip" sets OPENSEARCH_SKIPPED=true so the caller returns before writing .env.
choose_opensearch_model() {
    OPENSEARCH_SKIPPED=false
    # Prompt user for model selection
    while true; do
        read -r -p "Select model quality [1-8, default=1]: " user_choice </dev/tty

        # Use default if user just presses Enter
        if [ -z "$user_choice" ] || [ "$user_choice" = "1" ]; then
            OPENSEARCH_MODELS="all-MiniLM-L6-v2"
            OPENSEARCH_NEURAL_MODEL="huggingface/sentence-transformers/all-MiniLM-L6-v2"
            break
        fi

        # Validate input
        case "$user_choice" in
            2)
                OPENSEARCH_MODELS="all-mpnet-base-v2"
                OPENSEARCH_NEURAL_MODEL="huggingface/sentence-transformers/all-mpnet-base-v2"
                break
                ;;
            3)
                OPENSEARCH_MODELS="all-distilroberta-v1"
                OPENSEARCH_NEURAL_MODEL="huggingface/sentence-transformers/all-distilroberta-v1"
                break
                ;;
            4)
                OPENSEARCH_MODELS="paraphrase-multilingual-MiniLM-L12-v2"
                OPENSEARCH_NEURAL_MODEL="huggingface/sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
                break
                ;;
            5)
                OPENSEARCH_MODELS="multi-qa-MiniLM-L6-cos-v1"
                OPENSEARCH_NEURAL_MODEL="huggingface/sentence-transformers/multi-qa-MiniLM-L6-cos-v1"
                break
                ;;
            6)
                OPENSEARCH_MODELS="distiluse-base-multilingual-cased-v1"
                OPENSEARCH_NEURAL_MODEL="huggingface/sentence-transformers/distiluse-base-multilingual-cased-v1"
                break
                ;;
            7)
                # Download all models for complete offline support
                export DOWNLOAD_ALL_OPENSEARCH_MODELS=true
                OPENSEARCH_MODELS=""  # Empty means all models will be downloaded
                OPENSEARCH_NEURAL_MODEL="huggingface/sentence-transformers/all-MiniLM-L6-v2"
                echo ""
                echo -e "${GREEN}✓ Will download all 6 models (~2.6GB)${NC}"
                echo "This provides complete offline support with all quality tiers"
                echo ""
                break
                ;;
            8)
                OPENSEARCH_MODELS=""
                OPENSEARCH_NEURAL_MODEL="huggingface/sentence-transformers/all-MiniLM-L6-v2"
                echo ""
                echo -e "${YELLOW}⚠️  Skipping OpenSearch model download${NC}"
                echo "Model will download automatically on first use (causes delay)"
                echo ""
                OPENSEARCH_SKIPPED=true
                return 0
                ;;
            *)
                echo -e "${RED}Invalid choice. Please enter 1-8.${NC}"
                ;;
        esac
    done
}

select_opensearch_models() {
    # Re-run guard: skip if already configured in .env (only on re-runs)
    if [[ "$_FRESH_INSTALL" == "false" ]]; then
        local _existing_os_model
        _existing_os_model=$(grep '^OPENSEARCH_NEURAL_MODEL=' .env 2>/dev/null | cut -d= -f2-)
        if [[ -n "$_existing_os_model" ]]; then
            OPENSEARCH_NEURAL_MODEL="$_existing_os_model"
            # Derive short name for display
            OPENSEARCH_MODELS=$(basename "$OPENSEARCH_NEURAL_MODEL")
            echo "✓ OpenSearch neural model already configured: $OPENSEARCH_MODELS"
            return 0
        fi
    fi

    echo -e "${YELLOW}🔍 Selecting OpenSearch Neural Search Models...${NC}"
    echo ""

    # Auto-select optimal model based on use case
    local RECOMMENDED_MODEL="all-MiniLM-L6-v2"
    local RECOMMENDATION_REASON="Fast, lightweight, good for English keyword-heavy searches"

    print_opensearch_model_menu "$RECOMMENDED_MODEL" "$RECOMMENDATION_REASON"

    # Unattended: honor OPENSEARCH_MODELS env var if set, else default to fast model
    if is_unattended; then
        if [[ -n "${OPENSEARCH_MODELS:-}" ]]; then
            OPENSEARCH_NEURAL_MODEL="${OPENSEARCH_NEURAL_MODEL:-huggingface/sentence-transformers/${OPENSEARCH_MODELS}}"
            ot_log_unattended "Using OPENSEARCH_MODELS=${OPENSEARCH_MODELS} from environment"
        else
            OPENSEARCH_MODELS="all-MiniLM-L6-v2"
            OPENSEARCH_NEURAL_MODEL="huggingface/sentence-transformers/all-MiniLM-L6-v2"
            ot_log_unattended "OPENSEARCH_MODELS defaulted to ${OPENSEARCH_MODELS}"
        fi
        echo ""
        return 0
    fi

    choose_opensearch_model
    if [[ "$OPENSEARCH_SKIPPED" == "true" ]]; then
        return 0
    fi

    echo ""
    echo -e "${GREEN}✓ Selected model: ${OPENSEARCH_MODELS}${NC}"
    echo ""

    # Write immediately so the selection is saved even if the script is interrupted
    if [ -f .env ] && [[ -n "$OPENSEARCH_NEURAL_MODEL" ]]; then
        _replace_env_value OPENSEARCH_NEURAL_MODEL "$OPENSEARCH_NEURAL_MODEL"
    fi
}

# Ask which GPU to use until the answer is a valid index; leaves it in selected_gpu.
prompt_gpu_index() {
    # Prompt user for GPU selection
    while true; do
        read -r -p "Enter GPU index to use [0-$((GPU_COUNT-1))] (default: ${GPU_DEVICE_ID}): " selected_gpu </dev/tty

        # Use default if empty
        if [[ -z "$selected_gpu" ]]; then
            selected_gpu=$GPU_DEVICE_ID
            break
        fi

        # Validate input is a number
        if ! [[ "$selected_gpu" =~ ^[0-9]+$ ]]; then
            echo -e "${RED}❌ Invalid input. Please enter a number.${NC}"
            continue
        fi

        # Validate GPU index is within range
        if [[ $selected_gpu -ge 0 && $selected_gpu -lt $GPU_COUNT ]]; then
            break
        else
            echo -e "${RED}❌ Invalid GPU index. Please enter a number between 0 and $((GPU_COUNT-1)).${NC}"
        fi
    done
}

select_gpu_device() {
    # Only prompt if CUDA is detected and multiple GPUs are available
    if [[ "$DETECTED_DEVICE" != "cuda" ]] || [[ ${GPU_COUNT:-0} -le 1 ]]; then
        return 0
    fi

    # Unattended: honor GPU_DEVICE_ID env var if set, else keep the auto-detected default
    if is_unattended; then
        ot_log_unattended "GPU_DEVICE_ID pinned to ${GPU_DEVICE_ID:-0}"
        return 0
    fi

    echo ""
    echo -e "${YELLOW}🎮 Multiple GPUs Detected${NC}"
    echo "================================================="
    echo "Your system has ${GPU_COUNT} NVIDIA GPUs available."
    echo ""
    echo "Available GPUs:"
    echo ""

    # Display GPU list with detailed information
    nvidia-smi --query-gpu=index,name,memory.total,memory.free --format=csv,noheader | while IFS=, read -r idx name mem_total mem_free; do
        echo "  [${idx}] ${name} (${mem_total} total, ${mem_free} free)"
    done

    echo ""
    echo "Select which GPU to use for AI model downloads and transcription processing."
    echo "Consider GPU availability, memory, and existing workloads when choosing."
    echo ""

    prompt_gpu_index

    # Update GPU_DEVICE_ID with user selection
    GPU_DEVICE_ID=$selected_gpu

    # Get selected GPU details
    GPU_NAME=$(nvidia-smi --query-gpu=name --format=csv,noheader,nounits -i "$GPU_DEVICE_ID")
    GPU_MEMORY=$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits -i "$GPU_DEVICE_ID")

    echo ""
    echo -e "${GREEN}✓ Selected GPU ${GPU_DEVICE_ID}: ${GPU_NAME} (${GPU_MEMORY}MB)${NC}"
    echo ""
}

# Interactive vLLM setup: ask for the endpoint/key/model, then write them to .env.
llm_setup_vllm() {
    echo "✓ Configuring vLLM (Local server)"
    LLM_PROVIDER="vllm"
    read -r -p "Enter your vLLM server URL [http://localhost:8000/v1]: " vllm_url </dev/tty
    VLLM_BASE_URL=${vllm_url:-"http://localhost:8000/v1"}
    read -r -s -p "Enter your vLLM API key (optional): " vllm_key </dev/tty; echo
    VLLM_API_KEY=${vllm_key:-""}
    read -r -p "Enter your model name [gpt-oss]: " vllm_model </dev/tty
    VLLM_MODEL_NAME=${vllm_model:-"gpt-oss"}
    echo "✓ vLLM configured: $VLLM_BASE_URL with model $VLLM_MODEL_NAME"
    if [ -f .env ]; then
        _upsert_env "LLM_PROVIDER" "$LLM_PROVIDER"
        _upsert_env "VLLM_BASE_URL" "$VLLM_BASE_URL"
        if [[ -n "$VLLM_API_KEY" ]]; then _upsert_env "VLLM_API_KEY" "$VLLM_API_KEY"; fi
        if [[ -n "$VLLM_MODEL_NAME" ]]; then _upsert_env "VLLM_MODEL_NAME" "$VLLM_MODEL_NAME"; fi
    fi
}

# Interactive OpenAI setup: ask for the endpoint/key/model, then write them to .env.
llm_setup_openai() {
    echo "✓ Configuring OpenAI"
    LLM_PROVIDER="openai"
    read -r -s -p "Enter your OpenAI API key: " openai_key </dev/tty; echo
    OPENAI_API_KEY=$openai_key
    read -r -p "Enter OpenAI model [gpt-4o-mini]: " openai_model </dev/tty
    OPENAI_MODEL_NAME=${openai_model:-"gpt-4o-mini"}
    echo "✓ OpenAI configured with model $OPENAI_MODEL_NAME"
    if [ -f .env ]; then
        _upsert_env "LLM_PROVIDER" "$LLM_PROVIDER"
        _upsert_env "OPENAI_API_KEY" "$OPENAI_API_KEY"
        if [[ -n "$OPENAI_MODEL_NAME" ]]; then _upsert_env "OPENAI_MODEL_NAME" "$OPENAI_MODEL_NAME"; fi
    fi
}

# Interactive Ollama setup: ask for the endpoint/key/model, then write them to .env.
llm_setup_ollama() {
    echo "✓ Configuring Ollama"
    LLM_PROVIDER="ollama"
    read -r -p "Enter your Ollama server URL [http://localhost:11434]: " ollama_url </dev/tty
    OLLAMA_BASE_URL=${ollama_url:-"http://localhost:11434"}
    read -r -p "Enter Ollama model [llama2:7b-chat]: " ollama_model </dev/tty
    OLLAMA_MODEL_NAME=${ollama_model:-"llama2:7b-chat"}
    echo "✓ Ollama configured: $OLLAMA_BASE_URL with model $OLLAMA_MODEL_NAME"
    if [ -f .env ]; then
        _upsert_env "LLM_PROVIDER" "$LLM_PROVIDER"
        _upsert_env "OLLAMA_BASE_URL" "$OLLAMA_BASE_URL"
        if [[ -n "$OLLAMA_MODEL_NAME" ]]; then _upsert_env "OLLAMA_MODEL_NAME" "$OLLAMA_MODEL_NAME"; fi
    fi
}

# Interactive Anthropic Claude setup: ask for the endpoint/key/model, then write them to .env.
llm_setup_anthropic() {
    echo "✓ Configuring Anthropic Claude"
    LLM_PROVIDER="anthropic"
    read -r -s -p "Enter your Anthropic API key: " anthropic_key </dev/tty; echo
    ANTHROPIC_API_KEY=$anthropic_key
    read -r -p "Enter Claude model [claude-haiku-4-5-20251001]: " anthropic_model </dev/tty
    ANTHROPIC_MODEL_NAME=${anthropic_model:-"claude-haiku-4-5-20251001"}
    echo "✓ Anthropic Claude configured with model $ANTHROPIC_MODEL_NAME"
    if [ -f .env ]; then
        _upsert_env "LLM_PROVIDER" "$LLM_PROVIDER"
        _upsert_env "ANTHROPIC_API_KEY" "$ANTHROPIC_API_KEY"
        if [[ -n "$ANTHROPIC_MODEL_NAME" ]]; then _upsert_env "ANTHROPIC_MODEL_NAME" "$ANTHROPIC_MODEL_NAME"; fi
    fi
}

# Interactive OpenRouter setup: ask for the endpoint/key/model, then write them to .env.
llm_setup_openrouter() {
    echo "✓ Configuring OpenRouter"
    LLM_PROVIDER="openrouter"
    read -r -s -p "Enter your OpenRouter API key: " openrouter_key </dev/tty; echo
    OPENROUTER_API_KEY=$openrouter_key
    read -r -p "Enter OpenRouter model [anthropic/claude-3-haiku]: " openrouter_model </dev/tty
    OPENROUTER_MODEL_NAME=${openrouter_model:-"anthropic/claude-3-haiku"}
    echo "✓ OpenRouter configured with model $OPENROUTER_MODEL_NAME"
    if [ -f .env ]; then
        _upsert_env "LLM_PROVIDER" "$LLM_PROVIDER"
        _upsert_env "OPENROUTER_API_KEY" "$OPENROUTER_API_KEY"
        if [[ -n "$OPENROUTER_MODEL_NAME" ]]; then _upsert_env "OPENROUTER_MODEL_NAME" "$OPENROUTER_MODEL_NAME"; fi
    fi
}

# Explain what the LLM is used for and list the supported providers.
print_llm_intro() {
    echo -e "${YELLOW}🤖 LLM Configuration for AI Features${NC}"
    echo "=================================================="
    echo "OpenTranscribe includes AI features that require an LLM (Large Language Model):"
    echo "  • AI-powered transcript summarization with BLUF format"
    echo "  • Speaker identification suggestions"
    echo ""
    echo -e "${BLUE}Supported LLM Providers:${NC}"
    echo "1. vLLM (Default) - Local server with OpenAI-compatible API"
    echo "2. OpenAI - Official OpenAI API (requires API key)"
    echo "3. Ollama - Local Ollama server"
    echo "4. Anthropic Claude - Claude API (requires API key)"
    echo "5. OpenRouter - Multi-provider API service"
    echo ""
    echo -e "${YELLOW}💡 Configuration Options:${NC}"
    echo "• Configure now (recommended for vLLM users)"
    echo "• Skip configuration (you can set up later in .env file)"
    echo ""
}

# Interactive provider choice (REPLY holds the answer to "configure now?"); sets LLM_PROVIDER.
choose_llm_provider() {
    if [[ $REPLY =~ ^[Yy]$ ]]; then
        echo ""
        echo "Select your LLM provider:"
        echo "1) vLLM (Local server - recommended)"
        echo "2) OpenAI"
        echo "3) Ollama"
        echo "4) Anthropic Claude"
        echo "5) OpenRouter"
        echo "6) Skip (configure manually later)"

        read -p "Enter your choice (1-6): " -n 1 -r llm_choice </dev/tty
        echo
        echo

        case $llm_choice in
            1)
                llm_setup_vllm
                ;;
            2)
                llm_setup_openai
                ;;
            3)
                llm_setup_ollama
                ;;
            4)
                llm_setup_anthropic
                ;;
            5)
                llm_setup_openrouter
                ;;
            6|*)
                echo "⏭️  Skipping LLM configuration - you can configure manually in .env file"
                LLM_PROVIDER="vllm"  # Default
                ;;
        esac
    else
        echo "⏭️  Skipping LLM configuration - you can configure manually in .env file"
        echo "💡 Edit the LLM_* variables in .env file to enable AI features"
        LLM_PROVIDER="vllm"  # Default
    fi
}

configure_llm_settings() {
    # Unattended: honor LLM_PROVIDER and provider-specific env vars if set, else skip
    if is_unattended; then
        LLM_PROVIDER="${LLM_PROVIDER:-vllm}"
        ot_log_unattended "LLM_PROVIDER=${LLM_PROVIDER} (interactive LLM wizard skipped)"
        return 0
    fi

    # Re-run guard: skip if a non-default provider is already fully configured in .env.
    # vllm without a URL is the "not configured" default — still prompt in that case.
    local _existing_provider _existing_vllm_url
    _existing_provider=$(grep '^LLM_PROVIDER=' .env 2>/dev/null | cut -d= -f2-)
    _existing_vllm_url=$(grep '^VLLM_BASE_URL=' .env 2>/dev/null | cut -d= -f2-)
    if [[ -n "$_existing_provider" ]] && { [[ "$_existing_provider" != "vllm" ]] || [[ -n "$_existing_vllm_url" ]]; }; then
        LLM_PROVIDER="$_existing_provider"
        echo "✓ LLM already configured: $LLM_PROVIDER"
        return 0
    fi

    echo ""
    print_llm_intro

    read -p "Do you want to configure LLM settings now? (y/N) " -n 1 -r </dev/tty
    echo

    choose_llm_provider

    echo ""
    echo -e "${YELLOW}💡 LLM Configuration Notes:${NC}"
    echo "• AI features require a working LLM endpoint"
    echo "• You can change providers anytime by editing .env file"
    echo "• See .env.example for all available configuration options"
}

# Unattended HTTPS: take NGINX_SERVER_NAME from the environment, or keep the install HTTP-only and loopback-bound.
https_unattended() {
    if [[ -z "${NGINX_SERVER_NAME:-}" ]]; then
        ot_log_unattended "NGINX_SERVER_NAME not set; skipping HTTPS/NGINX setup"
        [[ "${FRONTEND_BIND_HOST:-}" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] || FRONTEND_BIND_HOST="127.0.0.1"
        _set_frontend_bind_host "$FRONTEND_BIND_HOST"
        NGINX_SERVER_NAME=""
        SSL_CONFIGURED=false
        return 0
    fi
    if ! ot_is_valid_hostname "$NGINX_SERVER_NAME"; then
        print_warning "NGINX_SERVER_NAME is not a valid hostname; skipping HTTPS/NGINX setup"
        _set_frontend_bind_host 127.0.0.1
        NGINX_SERVER_NAME=""
        SSL_CONFIGURED=false
        return 0
    fi
    # opentranscribe.sh reads NGINX_SERVER_NAME from .env only, never from the
    # installer's environment, so without this write the nginx overlay is never
    # selected and the stack silently comes up without HTTPS.
    write_nginx_server_name_to_env "$NGINX_SERVER_NAME"
    if [[ -f "nginx/ssl/server.crt" && -f "nginx/ssl/server.key" ]]; then
        ot_log_unattended "NGINX_SERVER_NAME=${NGINX_SERVER_NAME} written to .env; existing certificates will be used"
        SSL_CONFIGURED=true
    else
        ot_log_unattended "NGINX_SERVER_NAME=${NGINX_SERVER_NAME} written to .env; certificates are not generated unattended. Run: ./scripts/generate-ssl-cert.sh ${NGINX_SERVER_NAME} --auto-ip"
        SSL_CONFIGURED=false
    fi
}

# Explain what HTTPS is needed for and what skipping it costs.
print_https_intro() {
    echo -e "${YELLOW}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
    echo -e "${YELLOW}🔒 HTTPS/SSL Configuration${NC}"
    echo -e "${YELLOW}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
    echo ""
    echo "HTTPS is required for:"
    echo "  • Browser microphone recording from other devices"
    echo "  • Secure access from your local network"
    echo "  • Production/homelab deployments"
    echo ""
    echo "If you skip HTTPS:"
    echo "  • Sign-in passwords and transcripts travel across your network as plain text; anyone on it can read them"
    echo "  • The microphone works only in a browser on this computer, not on phones or other computers"
    echo "  • Sign-in can also fail on other devices (browsers refuse the session cookie over plain HTTP)"
    echo ""

    # On re-run where user previously said No, add context to avoid nagging
}

# Offer to generate the local CA and server certificate for NGINX_SERVER_NAME; records the answer in SSL_CONFIGURED.
# Called last in configure_https_settings, so its `return 0` ends that function exactly as it did inline.
https_generate_certificates() {
    # Check if SSL certificate generation script exists
    if [ -f "scripts/generate-ssl-cert.sh" ]; then
        echo ""
        echo -e "${YELLOW}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
        echo -e "${YELLOW}📜 SSL Certificate Generation${NC}"
        echo -e "${YELLOW}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
        echo ""

        # Check for existing certificates
        if [ -f "nginx/ssl/server.crt" ] && [ -f "nginx/ssl/server.key" ]; then
            echo -e "${YELLOW}⚠️  Existing SSL certificates detected!${NC}"
            echo "   nginx/ssl/server.crt and nginx/ssl/server.key already exist."
            echo ""
            read -p "Overwrite existing certificates? (y/N) " -n 1 -r </dev/tty
            echo
            echo
            if [[ ! $REPLY =~ ^[Yy]$ ]]; then
                print_info "Keeping existing certificates"
                SSL_CONFIGURED=true
                return 0
            fi
            echo ""
        fi

        read -p "Generate SSL certificates now? (Y/n) " -n 1 -r </dev/tty
        echo
        echo

        if [[ ! $REPLY =~ ^[Nn]$ ]]; then
            echo -e "${BLUE}Generating SSL certificates...${NC}"
            echo ""

            # Run the SSL certificate generation script with auto-IP detection
            if bash scripts/generate-ssl-cert.sh "$NGINX_SERVER_NAME" --auto-ip; then
                echo ""
                print_success "SSL certificates generated successfully!"
                SSL_CONFIGURED=true
            else
                print_warning "SSL certificate generation failed"
                echo "You can generate certificates later with:"
                echo "  cd $PROJECT_DIR && ./scripts/generate-ssl-cert.sh $NGINX_SERVER_NAME --auto-ip"
                SSL_CONFIGURED=false
            fi
        else
            print_info "Skipping certificate generation"
            echo "Generate certificates later with:"
            echo "  cd $PROJECT_DIR && ./scripts/generate-ssl-cert.sh $NGINX_SERVER_NAME --auto-ip"
            SSL_CONFIGURED=false
        fi
    else
        print_warning "SSL certificate generation script not found"
        echo "You may need to manually create certificates."
        SSL_CONFIGURED=false
    fi
}

configure_https_settings() {
    # Unattended: only configure HTTPS if NGINX_SERVER_NAME is pre-set in the environment
    if is_unattended; then
        https_unattended
        return 0
    fi

    # Re-run guard: skip if NGINX_SERVER_NAME is already set in .env
    local _existing_nginx
    _existing_nginx=$(grep '^NGINX_SERVER_NAME=' .env 2>/dev/null | cut -d= -f2- | tr -d '"')
    if [[ -n "$_existing_nginx" ]]; then
        NGINX_SERVER_NAME="$_existing_nginx"
        if [[ -f "nginx/ssl/server.crt" && -f "nginx/ssl/server.key" ]]; then
            SSL_CONFIGURED=true
        else
            SSL_CONFIGURED=false
        fi
        echo "✓ HTTPS already configured ($NGINX_SERVER_NAME)"
        return 0
    fi

    echo ""
    print_https_intro
    if [[ "$_FRESH_INSTALL" == "false" ]]; then
        echo -e "${YELLOW}ℹ️  HTTPS was not configured during initial setup.${NC}"
        echo ""
    fi

    read -p "Do you want to set up HTTPS with a certificate made on this server? (y/N) " -n 1 -r </dev/tty
    echo
    echo

    if [[ ! $REPLY =~ ^[Yy]$ ]]; then
        print_info "Skipping HTTPS setup - you can configure later"
        echo "To enable HTTPS later:"
        echo "  1. Run: cd $PROJECT_DIR && ./opentranscribe.sh setup-ssl"
        echo "  2. Or follow: https://docs.opentranscribe.app/docs/installation/small-business-lan"
        echo ""
        read -p "Expose directly on your LAN without HTTPS? (y/N) " -n 1 -r </dev/tty
        echo
        if [[ $REPLY =~ ^[Yy]$ ]]; then _set_frontend_bind_host 0.0.0.0; else _set_frontend_bind_host 127.0.0.1; fi
        NGINX_SERVER_NAME=""
        return 0
    fi

    # Prompt for hostname
    echo -e "${CYAN}Enter a hostname for your OpenTranscribe installation:${NC}"
    echo "(e.g., opentranscribe.local, transcribe.home, your-hostname.lan)"
    echo ""
    read -r -p "Hostname [opentranscribe.local]: " user_hostname </dev/tty
    NGINX_SERVER_NAME="${user_hostname:-opentranscribe.local}"

    # Validate hostname (basic check)
    if ! ot_is_valid_hostname "$NGINX_SERVER_NAME"; then
        print_warning "Hostname appears invalid, using default: opentranscribe.local"
        NGINX_SERVER_NAME="opentranscribe.local"
    fi

    echo ""
    print_success "Hostname set to: $NGINX_SERVER_NAME"

    write_nginx_server_name_to_env "$NGINX_SERVER_NAME"

    https_generate_certificates
}

# ===== model download and image pull =====

# Describe what will be downloaded and the configuration it is based on.
print_model_download_summary() {
    echo "OpenTranscribe requires several GB of AI models for transcription, speaker"
    echo "diarization, semantic search, chat reranking, and content redaction."
    echo "The exact size depends on WHISPER_MODEL and how many neural search models you enable."
    echo ""
    echo "Configuration summary:"
    echo "  • Hardware: $DETECTED_DEVICE ($COMPUTE_TYPE precision)"
    echo "  • Whisper Model: $WHISPER_MODEL"
    echo "  • HuggingFace Token: $([[ -n "$HUGGINGFACE_TOKEN" ]] && echo "✓ Configured" || echo "✗ Not configured")"
    echo ""

    # If HuggingFace token not set, offer one more chance to enter it
}

# No token yet: show the reminder and offer to take one now (it is saved to .env).
offer_hf_token_entry() {
    if [ -z "$HUGGINGFACE_TOKEN" ]; then
        print_warning "HuggingFace token not configured"
        echo ""
        echo "Without a token, speaker diarization will not work and models cannot be pre-downloaded."
        echo ""
        echo -e "${YELLOW}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
        echo -e "${RED}REMINDER: You need BOTH steps completed:${NC}"
        echo "  1. HuggingFace token (Read permissions)"
        echo "  2. Accept the gated model agreement:"
        echo "     • https://huggingface.co/pyannote/speaker-diarization-community-1"
        echo -e "${YELLOW}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
        echo ""
        read -p "Would you like to enter your HuggingFace token now? (y/N) " -n 1 -r </dev/tty
        echo
        echo

        if [[ $REPLY =~ ^[Yy]$ ]]; then
            echo "Please enter your HuggingFace token:"
            echo "(Token will be hidden for security)"
            read -r -s HUGGINGFACE_TOKEN </dev/tty
            echo

            # Strip any 'HUGGINGFACE_TOKEN=' prefix if user pasted it
            HUGGINGFACE_TOKEN="${HUGGINGFACE_TOKEN#HUGGINGFACE_TOKEN=}"

            # Validate and update .env file
            if [[ -n "$HUGGINGFACE_TOKEN" ]]; then
                # Update the token in .env file
                _replace_env_value HUGGINGFACE_TOKEN "$HUGGINGFACE_TOKEN"

                if [[ "$HUGGINGFACE_TOKEN" =~ ^hf_ ]]; then
                    print_success "HuggingFace token configured and saved to .env!"
                    echo ""
                    echo -e "${YELLOW}⚠️  FINAL REMINDER:${NC} Ensure you accepted the model agreement:"
                    echo "   • pyannote/speaker-diarization-community-1"
                    echo ""
                else
                    print_warning "Token doesn't start with 'hf_' - this may not be valid"
                    echo "Continuing anyway..."
                    echo ""
                fi
            else
                print_warning "No token entered - skipping model pre-download"
                echo ""
                HUGGINGFACE_TOKEN=""
            fi
        fi
    fi

    # If still no token, skip download
}

# Create models/ with the ownership the non-root containers need and warn when it is not writable.
prepare_model_cache_dirs() {
    # Create models directory structure with proper permissions
    print_info "Creating model cache directories with proper permissions..."

    # Create main directory and subdirectories. diar-native lands at the top level
    # (mounted at /models, not under ~/.cache like the others) — see
    # scripts/download-models.sh's own mkdir block for why it is included here anyway:
    # `bash scripts/download-models.sh models` below runs the diar-native download group
    # too, and its bind-mount source must exist and be owned correctly before that runs.
    mkdir -p models/huggingface models/torch models/nltk_data models/sentence-transformers models/opensearch-ml models/opensearch-synonyms models/diar-native models/password-blocklist

    # Set ownership to prevent permission issues in non-root containers
    # Container runs as UID 1000, so we need to ensure host directories are accessible
    if [ "$(id -u)" -eq 0 ]; then
        # Running as root - explicitly set ownership to UID 1000 for container compatibility
        echo "  Detected root user - setting ownership to UID 1000 for container compatibility"
        # appuser is uid 1000 / gid 999 in the backend image (issue #580).
        chown -R 1000:999 models
    else
        # Running as regular user - ensure current user owns the directories
        current_uid=$(id -u)
        current_gid=$(id -g)
        echo "  Setting ownership to current user (UID:GID $current_uid:$current_gid)"
        chown -R "$current_uid:$current_gid" models 2>/dev/null || true
    fi

    # Directories 755, files 644 (a blanket 755 made model files executable). Files owned
    # by another user cannot be changed by a non-root installer; report that instead of
    # aborting silently under set -e.
    if ! { find models -type d -exec chmod 755 {} + && find models -type f -exec chmod 644 {} +; } 2>/dev/null; then
        print_warning "Could not change permissions on some files under models/ (owned by another user?)"
        echo "  If you encounter permission errors, run: ./scripts/fix-model-permissions.sh"
    fi

    # Verify directories are writable
    if [ -w models/huggingface ] && [ -w models/torch ] && [ -w models/nltk_data ] && [ -w models/sentence-transformers ] && [ -w models/opensearch-ml ] && [ -w models/opensearch-synonyms ] && [ -w models/diar-native ] && [ -w models/password-blocklist ]; then
        echo "✓ Model cache directories created with proper permissions"
    else
        print_warning "Model directories exist but may not be writable"
        echo "  If you encounter permission errors, run: ./scripts/fix-model-permissions.sh"
    fi
}

# The pyannote download failed: explain why and ask whether to continue without models (exit 1 if not).
model_download_failed_prompt() {
    print_error "⚠️  ⚠️  CRITICAL: Model download failed"
    echo ""
    echo -e "${RED}╔══════════════════════════════════════════════════════════════════╗${NC}"
    echo -e "${RED}║  WITHOUT PYANNOTE MODELS, TRANSCRIPTION WILL NOT WORK!           ║${NC}"
    echo -e "${RED}╚══════════════════════════════════════════════════════════════════╝${NC}"
    echo ""
    echo -e "${YELLOW}What this means:${NC}"
    echo -e "  ${RED}• The transcription pipeline REQUIRES speaker diarization models${NC}"
    echo -e "  ${RED}• Without PyAnnote models, ALL transcriptions will FAIL${NC}"
    echo "  • Models will auto-download on first use (10-30 minute delay)"
    echo "  • First transcription attempt may fail if models can't download"
    echo ""
    echo -e "${YELLOW}Most common cause: Missing gated model access${NC}"
    echo "  You likely have NOT accepted the PyAnnote model agreement"
    echo ""
    echo -e "${CYAN}To fix before starting:${NC}"
    echo "  1. Accept the model agreement (URL shown above)"
    echo "  2. Wait 1-2 minutes for permissions to propagate"
    echo "  3. Run: cd $PROJECT_DIR && bash scripts/download-models.sh models"
    echo ""
    echo -e "${YELLOW}Or continue and fix later:${NC}"
    echo "  • Models will download when you first transcribe a file"
    echo "  • Ensure you've accepted model agreements before first use"
    echo ""

    # Ask if user wants to continue or abort with default to NO
    read -r -p "Continue setup WITHOUT models? (y/N): " continue_choice </dev/tty
    if [[ ! $continue_choice =~ ^[Yy]$ ]]; then
        print_error "Setup aborted - please fix model access and run setup again"
        echo ""
        echo "Quick fix steps:"
        echo "  1. Accept: https://huggingface.co/pyannote/speaker-diarization-community-1"
        echo "  2. Wait 1-2 minutes"
        echo "  3. Run setup again"
        exit 1
    fi

    print_warning "⚠️  Continuing WITHOUT models - transcription will not work until models download"
    echo ""
    return 0  # Return success to allow setup to continue
}

# Re-run case: take the token and Whisper model from .env when the shell variables are empty.
load_model_settings_from_env() {
    # Load token from .env if the shell var is empty (handles re-run case)
    if [[ -z "$HUGGINGFACE_TOKEN" ]]; then
        HUGGINGFACE_TOKEN=$(grep '^HUGGINGFACE_TOKEN=' .env 2>/dev/null | cut -d= -f2-)
    fi

    # Load whisper model from .env if shell var is empty (re-run case)
    if [[ -z "$WHISPER_MODEL" ]]; then
        WHISPER_MODEL=$(grep '^WHISPER_MODEL=' .env 2>/dev/null | cut -d= -f2-)
    fi
}

download_ai_models() {
    print_header "AI Model Pre-Download"

    # Unattended: skip all model downloads and let them fetch at first use
    if is_unattended; then
        ot_log_unattended "Skipping model pre-download (models will lazy-download on first use)"
        return 0
    fi

    load_model_settings_from_env

    # Skip if models were already successfully downloaded
    local _model_cache
    _model_cache=$(grep '^MODEL_CACHE_DIR=' .env 2>/dev/null | cut -d= -f2- | tr -d '"')
    _model_cache="${_model_cache:-./models}"
    if [ -f "$_model_cache/.download_complete" ]; then
        echo "✓ AI models already downloaded ($(cat "$_model_cache/.download_complete"))"
        return 0
    fi

    print_model_download_summary
    offer_hf_token_entry

    if [ -z "$HUGGINGFACE_TOKEN" ]; then
        print_info "Skipping model pre-download"
        echo ""
        echo "Models will be downloaded automatically when you first run the application."
        echo "This will cause a 10-30 minute delay on first use."
        echo ""
        echo "To pre-download models later:"
        echo "  1. Add your HuggingFace token to .env file"
        echo "  2. Run: cd $PROJECT_DIR && bash scripts/download-models.sh"
        echo ""
        read -p "Press Enter to continue setup..." -r </dev/tty
        echo
        return 0
    fi

    # Token is configured - proceed with download
    echo -e "${YELLOW}Ready to download AI models (several GB — see the list above)${NC}"
    echo "This will take 10-30 minutes depending on your internet speed."
    echo ""
    read -p "Start model download now? (Y/n) " -n 1 -r </dev/tty
    echo
    echo

    if [[ $REPLY =~ ^[Nn]$ ]]; then
        print_info "Skipping model pre-download"
        echo "Models will be downloaded automatically when you first run the application."
        echo ""
        echo "To download models later, run:"
        echo "  cd $PROJECT_DIR && bash scripts/download-models.sh"
        echo ""
        return 0
    fi

    # Check if scripts exist
    if [ ! -f "scripts/download-models.sh" ]; then
        print_warning "Model download script not found - skipping pre-download"
        echo "Models will be downloaded automatically when you first run the application."
        echo ""
        return 0
    fi

    print_info "Starting model download..."
    echo ""

    # Export necessary environment variables
    export HUGGINGFACE_TOKEN
    export WHISPER_MODEL
    export COMPUTE_TYPE
    export DETECTED_DEVICE
    export GPU_DEVICE_ID
    export OPENSEARCH_MODELS
    export OPENSEARCH_NEURAL_MODEL

    prepare_model_cache_dirs

    # Run the download script and capture exit status
    # Important: Use || true to prevent script exit on download failure
    set +e  # Temporarily disable exit on error
    bash scripts/download-models.sh models
    local download_exit_code=$?
    set -e  # Re-enable exit on error

    echo ""

    # Check download result and provide clear feedback
    if [ $download_exit_code -eq 0 ]; then
        print_success "✨ Models downloaded and cached successfully!"
        print_info "Docker containers will start with models ready to use"
        echo ""
        return 0
    else
        model_download_failed_prompt
    fi
}

validate_setup() {
    echo -e "${BLUE}✅ Validating setup...${NC}"

    # Check required files
    local required_files=(".env" "docker-compose.yml" "docker-compose.prod.yml" "opentranscribe.sh")
    for file in "${required_files[@]}"; do
        if [ -f "$file" ]; then
            echo "✓ $file exists"
        else
            echo -e "${RED}❌ $file missing${NC}"
            echo "Required file not found: $file"
            exit 1
        fi
    done

    # Validate Docker Compose (use production overlay) - now that .env exists
    echo "Validating Docker Compose configuration with .env file..."

    # For one-line installation, build contexts (./backend, ./frontend) don't exist
    # since we're using pre-built images from Docker Hub. We'll check if the
    # configuration can be parsed and validated for image-only deployment.
    local compose_error
    compose_error=$(docker compose -f docker-compose.yml -f docker-compose.prod.yml config 2>&1)
    local exit_code=$?

    # Check for specific errors vs warnings
    if [ $exit_code -eq 0 ]; then
        echo "✓ Docker Compose configuration valid (with .env file)"
    elif echo "$compose_error" | grep -q "build context.*does not exist"; then
        # Build contexts don't exist - this is expected for one-line installation
        echo "✓ Docker Compose configuration valid (using pre-built images)"
        echo "  Note: Build contexts not present (expected for Docker Hub deployment)"
    else
        # Real configuration error
        echo -e "${RED}❌ Docker Compose configuration validation failed${NC}"
        echo -e "${YELLOW}Error details:${NC}"
        echo "$compose_error" | head -15
        echo ""
        echo "This usually means:"
        echo "  1. Missing or invalid environment variables in .env"
        echo "  2. Syntax errors in docker-compose files"
        echo "  3. Missing required files referenced in docker-compose"
        echo "  4. Backend failed to apply Alembic migrations"
        echo ""
        if is_unattended; then
            ot_log_unattended "Aborting on compose validation failure (unattended mode)"
            exit 1
        fi
        read -p "Continue setup anyway? (y/N) " -n 1 -r </dev/tty
        echo
        if [[ ! $REPLY =~ ^[Yy]$ ]]; then
            exit 1
        fi
        echo "⚠️  Continuing with potentially invalid configuration..."
    fi

    echo "✓ Setup validation complete"
}

pull_docker_images() {
    print_header "Pulling Latest Docker Images"

    print_info "Pulling latest OpenTranscribe container images..."
    print_info "This ensures you have the newest features and fixes"
    echo ""

    # Pull images explicitly to ensure latest versions (use production overlay)
    if docker compose -f docker-compose.yml -f docker-compose.prod.yml pull; then
        print_success "Docker images pulled successfully"
        return 0
    else
        print_warning "Failed to pull some images - will use cached versions"
        print_info "You can manually pull images later with: docker compose -f docker-compose.yml -f docker-compose.prod.yml pull"
        return 1
    fi
}

# ===== summary =====

# `|| true` on each read is load-bearing, not defensive noise. This script
# runs under `set -e` AND `set -o pipefail`: when the key is absent from .env
# the `grep | cut` pipeline exits 1, that becomes the assignment's status, and
# the script dies. An absent optional key is the NORMAL case, so the whole
# summary aborted on it.
summary_env_val() { grep "^$1=" .env 2>/dev/null | cut -d= -f2- || true; }

# Fill the summary variables from .env when the shell has none (re-run case), and define every one.
summary_load_values() {
    # Load key values from .env if shell vars are empty (re-run case).
    #
    # ${VAR:-} on every read, NOT "$VAR". This script runs under `set -u`, and
    # several of these are only ever assigned by an INTERACTIVE prompt —
    # LLM_PROVIDER and VLLM_BASE_URL by the LLM configuration step, which
    # unattended mode skips entirely. A bare "$LLM_PROVIDER" therefore aborted
    # with "unbound variable" at the very last step of every unattended install,
    # AFTER the images had been pulled and everything was otherwise ready.
    #
    # That is the exact path used by OPENTRANSCRIBE_UNATTENDED=1, by any CI or
    # scripted install, and by the release-test harness — where it surfaced only
    # as "one-liner failed", because the abort happened before this function
    # printed anything at all.

    [[ -z "${WHISPER_MODEL:-}" ]]     && WHISPER_MODEL=$(summary_env_val WHISPER_MODEL)
    [[ -z "${HUGGINGFACE_TOKEN:-}" ]] && HUGGINGFACE_TOKEN=$(summary_env_val HUGGINGFACE_TOKEN)
    [[ -z "${LLM_PROVIDER:-}" ]]      && LLM_PROVIDER=$(summary_env_val LLM_PROVIDER)
    [[ -z "${NGINX_SERVER_NAME:-}" ]] && NGINX_SERVER_NAME=$(summary_env_val NGINX_SERVER_NAME | tr -d '"')
    [[ -z "${DETECTED_DEVICE:-}" ]]   && DETECTED_DEVICE=$(summary_env_val DETECTED_DEVICE)
    [[ -z "${COMPUTE_TYPE:-}" ]]      && COMPUTE_TYPE=$(summary_env_val COMPUTE_TYPE)
    [[ -z "${VLLM_BASE_URL:-}" ]]     && VLLM_BASE_URL=$(summary_env_val VLLM_BASE_URL)

    # Guarantee every one is DEFINED from here on, so the echo blocks below
    # cannot re-trigger the unbound-variable half of the same abort.
    WHISPER_MODEL="${WHISPER_MODEL:-}"; HUGGINGFACE_TOKEN="${HUGGINGFACE_TOKEN:-}"
    LLM_PROVIDER="${LLM_PROVIDER:-}"; NGINX_SERVER_NAME="${NGINX_SERVER_NAME:-}"
    DETECTED_DEVICE="${DETECTED_DEVICE:-}"; COMPUTE_TYPE="${COMPUTE_TYPE:-}"
    VLLM_BASE_URL="${VLLM_BASE_URL:-}"
}

print_configuration_summary() {
    # Configuration Summary (show first, above the fold)
    echo -e "${BLUE}📋 Configuration Summary${NC}"
    echo "┌─ Hardware:"
    echo "│  • Platform: $DETECTED_PLATFORM ($ARCH)"
    local device_line="$DETECTED_DEVICE ($COMPUTE_TYPE precision)"
    if cpu_forced; then
        device_line="cpu ($COMPUTE_TYPE precision), forced by --cpu / OPENTRANSCRIBE_FORCE_CPU"
    fi
    echo "│  • Device: $device_line"
    if [[ "$DETECTED_DEVICE" == "cuda" ]]; then
        if command -v nvidia-smi &> /dev/null; then
            GPU_NAME=$(nvidia-smi --query-gpu=name --format=csv,noheader,nounits -i "${GPU_DEVICE_ID:-0}" 2>/dev/null || echo "Unknown")
            GPU_MEMORY=$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits -i "${GPU_DEVICE_ID:-0}" 2>/dev/null || echo "Unknown")
            echo "│  • GPU: $GPU_NAME (${GPU_MEMORY}MB) [Device ID: ${GPU_DEVICE_ID:-0}]"
        fi
    fi
    echo "│"
    echo "└─ Application:"
    echo "   • Whisper Model: $WHISPER_MODEL"
    echo "   • Speaker Diarization: $([[ -n "$HUGGINGFACE_TOKEN" ]] && echo "✅ Enabled" || echo "⚠️  Not configured")"
    echo "   • LLM Provider: ${LLM_PROVIDER:-vllm}"
    # Show HTTPS status with more detail based on SSL_CONFIGURED
    if [[ -n "$NGINX_SERVER_NAME" ]]; then
        if [[ "$SSL_CONFIGURED" == "true" ]]; then
            echo "   • HTTPS/SSL: ✅ Ready ($NGINX_SERVER_NAME)"
        else
            echo "   • HTTPS/SSL: ⚠️  Hostname set ($NGINX_SERVER_NAME) - certificates pending"
        fi
    else
        echo "   • HTTPS/SSL: ⚠️  Not configured"
    fi
    echo "   • Project Location: $PROJECT_DIR"
    echo ""
}

print_cpu_mode_notes() {
    # CPU-mode advisory: explain the trade-offs and how to undo this choice.
    # Emitted whenever the running stack will use CPU for transcription —
    # whether the user passed --cpu or no GPU was detected.
    if [[ "$DETECTED_DEVICE" == "cpu" ]]; then
        echo -e "${YELLOW}╔══════════════════════════════════════════════════╗${NC}"
        echo -e "${YELLOW}║  🧮  CPU-Only Mode — Performance Notes          ║${NC}"
        echo -e "${YELLOW}╚══════════════════════════════════════════════════╝${NC}"
        if cpu_forced; then
            echo "   • Reason: forced via --cpu / OPENTRANSCRIBE_FORCE_CPU"
        else
            echo "   • Reason: no NVIDIA GPU detected on this host"
        fi
        echo "   • Whisper model: ${WHISPER_MODEL}"
        echo "       (CPU is too slow for large-v3-turbo — base/small recommended)"
        echo "   • Speaker detection: runs on the CPU here (slower). To skip it,"
        echo "       choose Off in Settings > Speaker Identification."
        echo "   To switch this install to GPU later: edit .env, set"
        echo "   FORCE_CPU_MODE=false, ensure nvidia-smi works, restart."
        echo ""
    fi
}

print_quick_start() {
    # QUICK START section (show last so users see it without scrolling)
    echo ""
    echo -e "${YELLOW}╔══════════════════════════════════════════════════╗${NC}"
    echo -e "${YELLOW}║  🚀  QUICK START - Get Up and Running Now!      ║${NC}"
    echo -e "${YELLOW}╚══════════════════════════════════════════════════╝${NC}"
    echo ""
    echo -e "${GREEN}1. Navigate to the project directory:${NC}"
    echo -e "   ${BLUE}cd $PROJECT_DIR${NC}"
    echo ""
    echo -e "${GREEN}2. Start OpenTranscribe:${NC}"
    echo -e "   ${BLUE}./opentranscribe.sh start${NC}"
    echo ""
    echo -e "${GREEN}3. Wait 30-60 seconds for services to initialize${NC}"
    echo ""
    echo -e "${GREEN}4. Open your browser and visit:${NC}"
    if [[ -n "$NGINX_SERVER_NAME" ]]; then
        echo -e "   ${BLUE}https://$NGINX_SERVER_NAME${NC}"
        echo ""
        echo -e "${YELLOW}   Note: Add '$NGINX_SERVER_NAME' to your DNS or /etc/hosts${NC}"
    else
        echo -e "   ${BLUE}http://localhost:${FRONTEND_PORT:-5173}${NC}"
    fi
    echo ""
    echo -e "${GREEN}5. Sign in as the bootstrap administrator:${NC}"
    echo -e "   Email:    ${BLUE}admin@example.com${NC} (or INITIAL_ADMIN_EMAIL from .env)"
    echo -e "   Password: set INITIAL_ADMIN_PASSWORD in .env before the first start; otherwise a"
    echo -e "             random password is generated and written to the backend log ONCE:"
    echo -e "             ${BLUE}./opentranscribe.sh logs backend | grep 'GENERATED password'${NC}"
    echo -e "   ${YELLOW}A generated password must be changed at first sign-in.${NC}"
    echo ""
    echo -e "${YELLOW}════════════════════════════════════════════════════${NC}"
    echo ""
}

print_service_urls() {
    # Access URLs
    echo -e "${BLUE}🌐 Service URLs (after starting)${NC}"
    if [[ -n "$NGINX_SERVER_NAME" ]]; then
        echo "  🔒 HTTPS Mode (via NGINX reverse proxy)"
        echo "  • Web Interface:     https://$NGINX_SERVER_NAME"
        echo "  • Documentation:     https://$NGINX_SERVER_NAME/docs/"
        echo "  • API:               https://$NGINX_SERVER_NAME/api"
        echo "  • API Documentation: https://$NGINX_SERVER_NAME/api/docs"
        echo "  • Task Monitor:      https://$NGINX_SERVER_NAME/flower/"
        echo "  • MinIO Console:     https://$NGINX_SERVER_NAME/minio/"
    else
        echo "  • Web Interface:     http://localhost:${FRONTEND_PORT:-5173}"
        echo "  • Documentation:     http://localhost:${FRONTEND_PORT:-5173}/docs/"
        echo "  • API Documentation: http://localhost:${BACKEND_PORT:-5174}/docs"
        echo "  • Task Monitor:      http://localhost:${FLOWER_PORT:-5175}/flower"
        echo "  • MinIO Console:     http://localhost:${MINIO_CONSOLE_PORT:-5179}"
    fi
    echo ""
}

print_management_commands() {
    # Management commands
    echo -e "${BLUE}📚 Useful Management Commands${NC}"
    echo -e "  ${BLUE}./opentranscribe.sh status${NC}  - Check service status"
    echo -e "  ${BLUE}./opentranscribe.sh logs${NC}    - View logs (Ctrl+C to exit)"
    echo -e "  ${BLUE}./opentranscribe.sh restart${NC} - Restart all services"
    echo -e "  ${BLUE}./opentranscribe.sh stop${NC}    - Stop all services"
    echo -e "  ${BLUE}./opentranscribe.sh help${NC}    - Show all commands"
    echo ""
}

print_setup_notices() {
    # Optional setup notices (collapsed, less prominent)
    if [[ -z "$HUGGINGFACE_TOKEN" ]]; then
        echo -e "${YELLOW}💡 Optional: Enable Speaker Diarization${NC}"
        echo "   To identify who said what in transcripts:"
        echo "   1. Get free token: https://huggingface.co/settings/tokens"
        echo "   2. Edit .env file: HUGGINGFACE_TOKEN=your_token_here"
        echo "   3. Run: ./opentranscribe.sh restart"
        echo ""
    fi

    if [[ -z "$VLLM_BASE_URL" && "$LLM_PROVIDER" == "vllm" ]]; then
        echo -e "${YELLOW}💡 Optional: Enable AI Summarization${NC}"
        echo "   To get AI-powered transcript summaries:"
        echo "   1. Set up LLM server (vLLM, Ollama, OpenAI, etc.)"
        echo "   2. Edit .env file and configure LLM_* variables"
        echo "   3. Run: ./opentranscribe.sh restart"
        echo ""
    fi

    if [[ "$DETECTED_DEVICE" == "cuda" && "$DOCKER_RUNTIME" != "nvidia" ]]; then
        echo -e "${YELLOW}⚠️  Note: NVIDIA GPU detected but runtime not fully configured${NC}"
        echo "   If you experience GPU issues:"
        echo "   https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/install-guide.html"
        echo ""
    fi
}

print_ssl_trust_notes() {
    # SSL certificate reminder — shown whenever HTTPS is configured so users
    # don't wonder why their browser shows a security warning on first visit.
    if [[ -n "$NGINX_SERVER_NAME" && "$SSL_CONFIGURED" == "true" ]]; then
        local _lan_ip
        _lan_ip="$(ot_detect_lan_ip)"
        echo -e "${YELLOW}🔒 HTTPS is set up. Trust the CA once on each device (browsers warn until you do):${NC}"
        echo "   Install this file on each device (the CA, not server.crt): $PROJECT_DIR/nginx/ssl/ca.crt"
        echo ""
        echo "   Chrome/Chromium:  chrome://settings/certificates → Authorities → Import"
        echo "   Firefox:          about:preferences#privacy → Certificates → View → Authorities → Import"
        echo "   Phones and other systems: docs.opentranscribe.app/docs/installation/small-business-lan"
        echo "   Keep nginx/ssl/ca.key on this server only; it can sign certificates your devices trust."
        echo ""
        echo "   Then add to /etc/hosts / router DNS:"
        echo "   ${_lan_ip:-<server-ip>}  $NGINX_SERVER_NAME"
        echo ""
        echo "   The certificate also covers this machine's IP addresses, so"
        if [[ -n "$_lan_ip" ]]; then
            echo "   https://${_lan_ip} works without a hosts entry."
        else
            echo "   https://<server-ip> works without a hosts entry."
        fi
        echo ""
    fi
}

display_summary() {
    summary_load_values

    echo ""
    echo -e "${GREEN}════════════════════════════════════════════════════${NC}"
    echo -e "${GREEN}🎉  OpenTranscribe Setup Complete!${NC}"
    echo -e "${GREEN}════════════════════════════════════════════════════${NC}"
    echo ""

    print_configuration_summary

    print_cpu_mode_notes

    print_quick_start

    print_service_urls

    print_management_commands

    print_setup_notices

    print_ssl_trust_notes
}

prompt_start() {
    # Skip in unattended mode
    [[ -n "${OPENTRANSCRIBE_UNATTENDED:-}" ]] && return 0

    echo ""
    local answer
    read -r -p "Start OpenTranscribe now? (Y/n): " answer </dev/tty
    answer="${answer:-Y}"
    if [[ "$answer" =~ ^[Yy] ]]; then
        echo ""
        echo -e "${BLUE}Starting OpenTranscribe...${NC}"
        cd "$PROJECT_DIR" || return 1
        ./opentranscribe.sh start
        echo ""
        if [[ -n "$NGINX_SERVER_NAME" && "$SSL_CONFIGURED" == "true" ]]; then
            echo -e "${GREEN}✅ OpenTranscribe is starting up!${NC}"
            echo -e "${YELLOW}   (allow 30-60 seconds for all services to initialize)${NC}"
            local _lan_ip
            _lan_ip="$(ot_detect_lan_ip)"
            echo ""
            echo -e "${YELLOW}🔒 Before opening your browser, complete these two steps:${NC}"
            echo ""
            echo -e "   ${BLUE}Step 1 — Trust the SSL certificate:${NC}"
            echo "   Chrome:  chrome://settings/certificates → Authorities → Import"
            echo "   Firefox: about:preferences#privacy → View Certificates → Authorities → Import"
            echo "   File:    $PROJECT_DIR/nginx/ssl/server.crt"
            echo ""
            echo -e "   ${BLUE}Step 2 — Add to /etc/hosts (or router DNS):${NC}"
            echo "   ${_lan_ip:-<server-ip>}  $NGINX_SERVER_NAME"
            echo "   Command: echo '${_lan_ip:-<server-ip>}  $NGINX_SERVER_NAME' | sudo tee -a /etc/hosts"
            echo ""
            echo -e "   Then visit: ${BLUE}https://$NGINX_SERVER_NAME${NC}"
            if [[ -n "$_lan_ip" ]]; then
                echo -e "   Or by address (no hosts entry needed): ${BLUE}https://${_lan_ip}${NC}"
            fi
        else
            echo -e "${GREEN}✅ OpenTranscribe is starting up at http://localhost:${FRONTEND_PORT:-5173}${NC}"
            echo -e "${YELLOW}   (allow 30-60 seconds for all services to initialize)${NC}"
        fi
    else
        echo ""
        echo "When you're ready, start with:"
        echo -e "   ${BLUE}cd $PROJECT_DIR && ./opentranscribe.sh start${NC}"
    fi
}

# ===== main =====

# Usage text for -h/--help.
print_installer_help() {
    cat <<'EOF'
setup-opentranscribe.sh installs OpenTranscribe (Docker Compose) from a published release.

Usage: setup-opentranscribe.sh [--cpu] [--lite] [--version vX.Y.Z] [--branch <ref>] [--allow-unsigned]

Options:
  --lite      Install the CPU-only 'lite' deployment: the much
              smaller opentranscribe-backend-lite image, with
              transcription and speaker detection done by a cloud
              provider you configure after install. Needs a
              provider account and the audio leaves the machine;
              small image, fast. Implies --cpu. Persists
              DEPLOYMENT_MODE=lite. The default on arm64.
  --cpu       Run on the CPU with the full image: skip GPU
              detection and never load the GPU overlay.
              Persists FORCE_CPU_MODE=true. Everything runs locally: private,
              no provider account, much slower than a GPU (CPU-optimised pipeline
              planned: https://docs.opentranscribe.app/roadmap). Also use it where Docker reports the NVIDIA runtime
              but containers cannot reach the GPU (for example
              WSL2 without a WSL-capable Windows driver, which
              fails with an nvidia-container-cli error).
  --version vX.Y.Z
              Install a specific published release. Compose files
              are downloaded at that tag and images are pinned to
              it, so the install is reproducible and can be rolled
              back. Default: the latest GitHub Release.
  --branch <ref>
              Install from a git ref with :latest images. TESTING
              ONLY - the result is not reproducible.
  --allow-unsigned
              For this run only, install a ref that publishes no signed
              release metadata (a --branch, or a release before v0.7.0).
              Signed metadata that fails verification is still refused.
  -h, --help  Show this help and exit.

Environment variables:
  OPENTRANSCRIBE_FORCE_CPU  Any non-empty value behaves like --cpu
  OPENTRANSCRIBE_LITE       Any non-empty value acts as --lite
  OPENTRANSCRIBE_UNATTENDED Non-empty = no prompts; use defaults and
                            pre-set variables (see the script header)
  OPENTRANSCRIBE_VERSION    Same as --version
  OPENTRANSCRIBE_BRANCH     Same as --branch
EOF
}

# Exits 2 when a value-taking flag was given without a value: flag, example, value.
require_flag_value() {
    [[ -n "${3:-}" ]] || { echo "$1 needs a value, e.g. $1 $2"; exit 2; }
}

# Consume every command-line flag; each sets the same variable as its OPENTRANSCRIBE_* env var,
# so the flag wins when both are given. All flags are consumed before any setup step runs.
parse_installer_args() {
    # The signature override is a per-run flag only; a value left in the environment must not enable it.
    RELEASE_ALLOW_UNSIGNED=0
    local flag
    while [[ $# -gt 0 ]]; do
        flag="$1"
        shift
        case "$flag" in
            --allow-unsigned)
                # Accept a ref that publishes no signed metadata (a branch, or a release before 0.7.0).
                # An invalid signature or a hash mismatch is still refused.
                RELEASE_ALLOW_UNSIGNED=1
                ;;
            --cpu)
                # CPU-only on the full image: no GPU probing, no GPU overlay.
                FORCE_CPU="true"
                ;;
            --lite)
                # CPU-only lite image + cloud ASR. Implies --cpu (the lite image carries no
                # CUDA runtime), and persists DEPLOYMENT_MODE=lite so opentranscribe.sh
                # selects docker-compose.lite.yml on every subsequent start, not just this one.
                LITE_MODE="true"
                FORCE_CPU="true"
                ;;
            --version)
                # Pin to a specific release. Equivalent to OPENTRANSCRIBE_VERSION.
                require_flag_value --version v0.5.0 "${1:-}"
                OPENTRANSCRIBE_VERSION="$1"
                shift
                ;;
            --branch)
                # Install from a git ref instead of a release. Testing only:
                # unpinned, uses :latest images, not reproducible.
                require_flag_value --branch master "${1:-}"
                OPENTRANSCRIBE_BRANCH="$1"
                shift
                ;;
            -h|--help)
                print_installer_help
                exit 0
                ;;
            *)
                # Fatal, not a warning: a warn-and-continue installs a different shape than the
                # one asked for, and the warning scrolls off the top of a `curl | bash`.
                # Exit 2 (misuse) matches the missing-value rejection above.
                echo -e "${RED}❌ Unknown argument: $flag${NC}" >&2
                echo "   Run with --help to see the supported flags." >&2
                exit 2
                ;;
        esac
    done
}

announce_install_mode() {
    if [[ "$LITE_MODE" == "true" ]]; then
        echo -e "${BLUE}ℹ️  Lite (CPU-only) install mode selected — DEPLOYMENT_MODE=lite${NC}"
        echo "   Backend image: opentranscribe-backend-lite (no CUDA, no local ASR model)"
        echo "   Transcription requires a cloud ASR provider, configured after install"
        echo "   in Settings. See docs: API-Lite Deployment."
        return 0
    fi
    if cpu_forced; then
        echo -e "${BLUE}ℹ️  CPU-only install mode selected (full image, GPU detection and GPU overlay skipped)${NC}"
    fi
}

enable_unattended_without_tty() {
    # Auto-enable unattended mode when /dev/tty is unavailable (CI, Docker without -it, etc.)
    # The interactive read prompts all use </dev/tty; without it they would produce an
    # obscure error rather than a helpful message.
    if [[ ! -e /dev/tty ]] && ! is_unattended; then
        echo -e "${YELLOW}⚠️  No terminal device (/dev/tty) detected — enabling unattended mode.${NC}"
        echo "   Pre-set environment variables to customise defaults (see script header)."
        echo "   Example: OPENTRANSCRIBE_UNATTENDED=1 HUGGINGFACE_TOKEN=hf_xxx bash setup-opentranscribe.sh"
        echo ""
        export OPENTRANSCRIBE_UNATTENDED=1
    fi
}

main() {
    parse_installer_args "$@"

    # Decide WHAT to install before downloading anything.
    resolve_install_ref
    export OPENTRANSCRIBE_BRANCH OT_IMAGE_TAG

    announce_install_mode

    enable_unattended_without_tty

    # Run setup steps
    detect_platform
    check_dependencies
    # Note: check_network_connectivity is already called inside check_dependencies()
    configure_docker_runtime
    setup_project_directory
    create_configuration_files
    configure_environment
    configure_https_settings
    download_ai_models
    validate_setup
    # A failed pull is documented as "will use cached versions" (pull_docker_images returns 1 after
    # saying so), but under `set -e` the bare call aborted the whole install instead -- a registry
    # that denies one image (MinIO's quay.io repo, 2026-10-31) killed setup even with a warm cache.
    pull_docker_images || true
    display_summary
    prompt_start
}

# Execute main function
main "$@"
