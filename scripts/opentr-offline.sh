#!/bin/bash

# OpenTranscribe Offline Management Script
# Wrapper around standard OpenTranscribe operations for offline deployments
# Usage: ./opentr-offline.sh [command] [options]

# Installation directory
INSTALL_DIR="/opt/opentranscribe"
# Compose files are built dynamically to ensure correct override order
# CRITICAL: offline.yml MUST be last to ensure offline settings override everything
BASE_COMPOSE_FILE="$INSTALL_DIR/docker-compose.yml"
OFFLINE_COMPOSE_FILE="$INSTALL_DIR/deploy/compose/docker-compose.offline.yml"
GPU_SCALE_COMPOSE_FILE="$INSTALL_DIR/deploy/compose/docker-compose.gpu-scale.yml"
ENGINE_GPU_COMPOSE_FILE="$INSTALL_DIR/deploy/compose/docker-compose.engine-gpu.yml"
# The engine's internal secret FILE (compose secret ot_engine_internal_secret). Exported so
# compose interpolation and ensure_engine_secret agree on one path.
export OT_ENGINE_SECRET_FILE="${OT_ENGINE_SECRET_FILE:-$INSTALL_DIR/secrets/ot_engine_internal_secret}"

# The Compose floor check (ot_compose_version_ok) is opentranscribe.sh's, written into the package
# by build-offline-package.sh. Sourced before this file's own functions so theirs win on a clash.
if [ ! -f "$INSTALL_DIR/scripts/layout-migration.sh" ]; then
    echo "$INSTALL_DIR/scripts/layout-migration.sh is missing; reinstall the package or rebuild it with build-offline-package.sh" >&2
    exit 1
fi
# shellcheck source=/dev/null  # written into the package by build-offline-package.sh
. "$INSTALL_DIR/scripts/layout-migration.sh"

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
CYAN='\033[0;36m'
NC='\033[0m' # No Color

#######################
# HELPER FUNCTIONS
#######################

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

# Display help menu
show_help() {
    echo -e "${CYAN}🚀 OpenTranscribe Offline Management${NC}"
    echo "-------------------------------"
    echo "Usage: ./opentr.sh [command] [options]"
    echo ""
    echo "Basic Commands:"
    echo "  start [--gpu-scale]      - Start all services"
    echo "                             --gpu-scale: Enable multi-GPU worker scaling"
    echo "  stop                     - Stop all services"
    echo "  restart [--gpu-scale]    - Restart all services"
    echo "  status                   - Show service status"
    echo "  logs [service]           - View logs (all services by default)"
    echo ""
    echo "Service Management:"
    echo "  restart-backend          - Restart backend services only"
    echo "  restart-frontend         - Restart frontend only"
    echo "  shell [service]          - Open shell in a service container"
    echo ""
    echo "Maintenance:"
    echo "  health                   - Check health status of all services"
    echo "  clean                    - Clean up stopped containers and unused volumes"
    echo "  backup                   - Create database backup"
    echo "  help                     - Show this help menu"
    echo ""
    echo "Examples:"
    echo "  ./opentr.sh start"
    echo "  ./opentr.sh start --gpu-scale      # Enable multi-GPU scaling"
    echo "  ./opentr.sh logs backend"
    echo "  ./opentr.sh restart-backend"
    echo ""
}

# Check if running from correct directory
check_location() {
    if [ ! -f "$INSTALL_DIR/docker-compose.yml" ] || [ ! -f "$INSTALL_DIR/deploy/compose/docker-compose.offline.yml" ]; then
        print_error "Docker Compose files not found in: $INSTALL_DIR"
        print_info "Required: docker-compose.yml and deploy/compose/docker-compose.offline.yml"
        exit 1
    fi
}

# Check if .env file exists and has required values
check_env() {
    if [ ! -f "$INSTALL_DIR/.env" ]; then
        print_error "Configuration file not found: $INSTALL_DIR/.env"
        exit 1
    fi

    # No HuggingFace-token check, by design: every service in deploy/compose/docker-compose.offline.yml is
    # pinned to HF_HUB_OFFLINE=1 and the models arrive pre-downloaded in the package, so a token
    # could never be used here (the installer says the same). Warning about its absence told
    # operators to fix something that does not exist.
    # shellcheck source=/dev/null  # Runtime .env file, not available during static analysis
    source "$INSTALL_DIR/.env"
}

# 32 random bytes as hex, mode 0600, created only when missing, never printed. `docker compose
# up` fails when the file is absent. Same body as opentranscribe.sh's ensure_engine_secret.
ensure_engine_secret() {
    local file="${OT_ENGINE_SECRET_FILE:-$INSTALL_DIR/secrets/ot_engine_internal_secret}"
    [ -s "$file" ] && return 0
    mkdir -p "$(dirname "$file")"
    (
        umask 077
        head -c 32 /dev/urandom | od -An -v -tx1 | tr -d ' \n' >"$file"
    )
    chmod 600 "$file"
}

# Compose command wrapper - COMPOSE_FILES must be set before calling
dc() {
    if [ -z "$COMPOSE_FILES" ]; then
        print_error "COMPOSE_FILES not set! This is a bug."
        exit 1
    fi
    docker compose $COMPOSE_FILES "$@"
}

# Build compose files list in correct order
# Order: base.yml -> [gpu-scale.yml] -> [engine-gpu.yml] -> offline.yml (offline MUST be last)
build_compose_files() {
    local use_gpu_scale="$1"

    COMPOSE_FILES="-f $BASE_COMPOSE_FILE"

    # Add GPU scaling BEFORE offline (if requested)
    if [ "$use_gpu_scale" = "true" ]; then
        if [ -f "$GPU_SCALE_COMPOSE_FILE" ]; then
            COMPOSE_FILES="$COMPOSE_FILES -f $GPU_SCALE_COMPOSE_FILE"
        else
            print_warning "deploy/compose/docker-compose.gpu-scale.yml not found - GPU scaling not available"
        fi
    fi

    # The engine (ot-engine) runs in every stack from docker-compose.yml. Its GPU reservation
    # joins the chain on a host where nvidia-smi -L works, unless this is a lite install (the
    # CPU profile). Same probe the GPU-scale overlay uses, so the engine never claims a device
    # the rest of this install cannot see. .env is sourced here because cmd_stop()/cmd_restart()
    # never call check_env().
    if [ -z "${DEPLOYMENT_MODE:-}" ] && [ -f "$INSTALL_DIR/.env" ]; then
        # shellcheck source=/dev/null  # Runtime .env file, not available during static analysis
        source "$INSTALL_DIR/.env"
    fi
    local deployment_mode_lc
    deployment_mode_lc=$(printf '%s' "${DEPLOYMENT_MODE:-}" | tr '[:upper:]' '[:lower:]')
    if [ "$deployment_mode_lc" != "lite" ] && [ -f "$ENGINE_GPU_COMPOSE_FILE" ] && nvidia-smi -L >/dev/null 2>&1; then
        COMPOSE_FILES="$COMPOSE_FILES -f $ENGINE_GPU_COMPOSE_FILE"
        print_info "Engine GPU reservation enabled"
    fi

    # ALWAYS add offline last to ensure offline settings override everything
    COMPOSE_FILES="$COMPOSE_FILES -f $OFFLINE_COMPOSE_FILE"
}

#######################
# COMMANDS
#######################

cmd_start() {
    local use_gpu_scale="false"

    # Parse optional flags
    while [ $# -gt 0 ]; do
        case "$1" in
            --gpu-scale)
                use_gpu_scale="true"
                shift
                ;;
            *)
                shift
                ;;
        esac
    done

    print_info "Starting OpenTranscribe..."

    # Build compose files in correct order (offline.yml MUST be last)
    build_compose_files "$use_gpu_scale"

    if [ "$use_gpu_scale" = "true" ]; then
        print_info "Multi-GPU scaling enabled"
    fi

    check_env
    ensure_engine_secret

    dc up -d

    print_success "OpenTranscribe started"
    print_info "Access the application at: http://localhost:5173"
    if [ "$use_gpu_scale" = "true" ]; then
        print_info "View GPU scaled workers: ./opentr.sh logs celery-worker-gpu-scaled"
    else
        print_info "View logs with: ./opentr.sh logs"
    fi
}

cmd_stop() {
    print_info "Stopping OpenTranscribe..."

    # Build compose files (no gpu-scale for stop)
    build_compose_files "false"

    dc down

    print_success "OpenTranscribe stopped"
}

cmd_restart() {
    local use_gpu_scale="false"

    # Parse optional flags
    while [ $# -gt 0 ]; do
        case "$1" in
            --gpu-scale)
                use_gpu_scale="true"
                shift
                ;;
            *)
                shift
                ;;
        esac
    done

    print_info "Restarting OpenTranscribe..."

    # Build compose files in correct order (offline.yml MUST be last)
    build_compose_files "$use_gpu_scale"

    if [ "$use_gpu_scale" = "true" ]; then
        print_info "Multi-GPU scaling enabled"
    fi

    dc restart

    print_success "OpenTranscribe restarted"
}

cmd_status() {
    print_info "Service Status:"
    echo ""

    # Build compose files (no gpu-scale for status)
    build_compose_files "false"

    dc ps
}

cmd_logs() {
    local service="${1:-}"

    # Build compose files (no gpu-scale for logs)
    build_compose_files "false"

    if [ -n "$service" ]; then
        print_info "Viewing logs for: $service"
        dc logs -f "$service"
    else
        print_info "Viewing logs for all services (Ctrl+C to exit)"
        dc logs -f
    fi
}

cmd_restart_backend() {
    print_info "Restarting backend services..."

    # Build compose files (no gpu-scale for restart-backend)
    build_compose_files "false"

    dc restart backend celery-worker celery-download-worker celery-cpu-worker celery-nlp-worker \
        celery-embedding-worker celery-redaction celery-cloud-asr-worker celery-beat flower

    print_success "Backend services restarted"
}

cmd_restart_frontend() {
    print_info "Restarting frontend..."

    # Build compose files (no gpu-scale for restart-frontend)
    build_compose_files "false"

    dc restart frontend

    print_success "Frontend restarted"
}

cmd_shell() {
    local service="${1:-backend}"

    print_info "Opening shell in $service container..."

    # Build compose files (no gpu-scale for shell)
    build_compose_files "false"

    dc exec "$service" /bin/bash
}

cmd_health() {
    print_info "Checking service health..."
    echo ""

    # Build compose files (no gpu-scale for health)
    build_compose_files "false"

    # Check each service
    local services=("postgres" "redis" "minio" "opensearch" "backend" "celery-worker" "celery-download-worker" "celery-cpu-worker" "celery-nlp-worker" "celery-embedding-worker" "celery-redaction" "celery-cloud-asr-worker" "celery-beat" "frontend" "flower" "docs")

    for service in "${services[@]}"; do
        if dc ps "$service" 2>/dev/null | grep -q "Up"; then
            local health
            health=$(dc ps "$service" | grep "$service" | awk '{print $6}')
            if [[ "$health" == *"healthy"* ]]; then
                echo -e "  ${GREEN}✓${NC} $service - healthy"
            elif [[ "$health" == *"unhealthy"* ]]; then
                echo -e "  ${RED}✗${NC} $service - unhealthy"
            else
                echo -e "  ${YELLOW}⚠${NC} $service - running (no health check)"
            fi
        else
            echo -e "  ${RED}✗${NC} $service - not running"
        fi
    done
    echo ""
}

cmd_clean() {
    print_warning "This will remove OpenTranscribe containers and volumes"
    print_warning "All data will be lost (database, uploads, models cache)"
    read -p "Continue? (y/N) " -n 1 -r
    echo

    if [[ ! $REPLY =~ ^[Yy]$ ]]; then
        print_info "Cancelled"
        exit 0
    fi

    # Build compose files (no gpu-scale for clean)
    build_compose_files "false"

    print_info "Stopping OpenTranscribe services..."
    dc down

    print_info "Removing OpenTranscribe containers and volumes..."
    dc down -v

    print_success "Cleanup complete - OpenTranscribe containers and volumes removed"
    print_info "Models cache preserved at: ${MODEL_CACHE_DIR:-/opt/opentranscribe/models}"
}

cmd_backup() {
    print_info "Creating database backup..."

    # Build compose files (no gpu-scale for backup)
    build_compose_files "false"

    local backup_dir="$INSTALL_DIR/backups"
    mkdir -p "$backup_dir"

    local backup_file
    backup_file="$backup_dir/opentranscribe_backup_$(date +%Y%m%d_%H%M%S).sql"

    if dc exec -T postgres pg_dump -U postgres opentranscribe >"$backup_file"; then
        print_success "Backup created: $backup_file"
        local size
        size=$(du -sh "$backup_file" | cut -f1)
        print_info "Backup size: $size"
    else
        print_error "Backup failed"
        exit 1
    fi
}

#######################
# MAIN
#######################

main() {
    # Check if we're in the right location
    check_location

    # Get command
    local command="${1:-help}"
    shift || true

    case "$command" in
        start)
            ot_compose_version_ok || exit 1
            cmd_start "$@"
            ;;
        stop)
            cmd_stop
            ;;
        restart)
            ot_compose_version_ok || exit 1
            cmd_restart "$@"
            ;;
        status)
            cmd_status
            ;;
        logs)
            cmd_logs "$@"
            ;;
        restart-backend)
            cmd_restart_backend
            ;;
        restart-frontend)
            cmd_restart_frontend
            ;;
        shell)
            cmd_shell "$@"
            ;;
        health)
            cmd_health
            ;;
        clean)
            cmd_clean
            ;;
        backup)
            cmd_backup
            ;;
        help | --help | -h)
            show_help
            ;;
        *)
            print_error "Unknown command: $command"
            echo ""
            show_help
            exit 1
            ;;
    esac
}

# Run main function
main "$@"
