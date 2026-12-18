#!/bin/bash
# =============================================================================
# Fix Model Cache Permissions for Non-Root User Migration
# =============================================================================
# This script fixes ownership of model cache directories for the non-root
# user implementation in OpenTranscribe backend containers.
#
# USAGE:
#   ./scripts/ops/fix-model-permissions.sh
#
# WHAT IT DOES:
#   - Changes ownership of model cache directories to the container user
#     (UID:GID 1000:999 — appuser; see CONTAINER_UID_GID in scripts/lib/common.sh)
#   - Ensures proper permissions (755 for directories, 644 for files)
#   - Works with both host-mounted volumes and Docker volumes
#
# REQUIREMENTS:
#   - Docker installed and running
#   - User must have permission to run Docker commands (or use sudo)
#
# =============================================================================

set -e # Exit on error

# Container user ownership. appuser in the backend image is `useradd -u 1000` (UID pinned)
# but `groupadd -r appuser` (system group, no GID pin) — it lands at gid 999, so a chown to
# 1000:1000 sets a group that does not exist in the image (issue #580). Kept in sync with
# CONTAINER_UID_GID in scripts/lib/common.sh; this script is standalone, so it defines its own.
CONTAINER_UID_GID="${CONTAINER_UID_GID:-1000:999}"

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m' # No Color

# Get the script directory and project root
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

# read_env_value comes from scripts/lib/common.sh, the one reader that follows Compose's .env grammar.
# env_reader.py is a dev/CI-only helper that never reaches a standalone install (issue #590/#581);
# common.sh is in release-manifest.txt, so it is always beside this script.
if [ ! -f "$SCRIPT_DIR/../lib/common.sh" ]; then
    echo "scripts/lib/common.sh is missing next to $(basename "${BASH_SOURCE[0]}"); it is part of every release (release-manifest.txt)." >&2
    exit 1
fi
# shellcheck source=scripts/lib/common.sh
. "$SCRIPT_DIR/../lib/common.sh"

echo -e "${GREEN}OpenTranscribe Model Cache Permission Fixer${NC}"
echo "=============================================="
echo ""

# Read MODEL_CACHE_DIR from .env file if it exists. An already-exported MODEL_CACHE_DIR
# wins over .env -- the `${VAR:-...}` pattern every other script in this repo uses for a
# .env read. This used to be a bare assignment that clobbered a caller's exported value
# (issue #602).
if [ -f "$PROJECT_ROOT/.env" ]; then
    # read_env_value, not env_reader.py -- this script ships to end users and
    # env_reader.py does not (see the sourcing block above).
    MODEL_CACHE_DIR="${MODEL_CACHE_DIR:-$(read_env_value MODEL_CACHE_DIR "$PROJECT_ROOT/.env")}"
    export MODEL_CACHE_DIR
fi

# Use default if not set.
MODEL_CACHE_DIR="${MODEL_CACHE_DIR:-$PROJECT_ROOT/models}"

# Anchor a relative value (the shipped .env.example default, `./models`) to PROJECT_ROOT
# rather than the caller's CWD. Unanchored, running this script from anywhere but the repo
# root either silently no-ops (the CWD-relative path doesn't exist there, so the
# "directory does not exist yet" branch below fires and skips) or, worse, chowns an
# unrelated directory that happens to exist at that CWD-relative path (issue #602).
case "$MODEL_CACHE_DIR" in
    /*) ;;
    *) MODEL_CACHE_DIR="$PROJECT_ROOT/$MODEL_CACHE_DIR" ;;
esac

echo -e "${YELLOW}Model cache directory: ${MODEL_CACHE_DIR}${NC}"
echo ""

# Check if model directory exists
if [ ! -d "$MODEL_CACHE_DIR" ]; then
    echo -e "${YELLOW}Warning: Model cache directory does not exist yet.${NC}"
    echo "This is normal for fresh installations. Skipping permission fix."
    echo ""
    exit 0
fi

# Function to fix permissions using Docker
fix_permissions_docker() {
    echo -e "${GREEN}Fixing permissions using Docker container...${NC}"

    if docker run --rm --entrypoint sh --user 0:0 \
        -v "$MODEL_CACHE_DIR:/models" \
        "$OT_HELPER_IMAGE" \
        -c "chown -R $CONTAINER_UID_GID /models && find /models -type d -exec chmod 755 {} \; && find /models -type f -exec chmod 644 {} \;"; then
        echo -e "${GREEN}✓ Permissions fixed successfully!${NC}"
        return 0
    else
        echo -e "${RED}✗ Failed to fix permissions using Docker${NC}"
        return 1
    fi
}

# Function to fix permissions using sudo (fallback)
fix_permissions_sudo() {
    echo -e "${YELLOW}Attempting to fix permissions using sudo...${NC}"

    if ! command -v sudo &>/dev/null; then
        echo -e "${RED}✗ sudo not available${NC}"
        return 1
    fi

    if sudo chown -R "$CONTAINER_UID_GID" "$MODEL_CACHE_DIR" &&
        sudo find "$MODEL_CACHE_DIR" -type d -exec chmod 755 {} \; &&
        sudo find "$MODEL_CACHE_DIR" -type f -exec chmod 644 {} \;; then
        echo -e "${GREEN}✓ Permissions fixed successfully using sudo!${NC}"
        return 0
    else
        echo -e "${RED}✗ Failed to fix permissions using sudo${NC}"
        return 1
    fi
}

# Try Docker method first
if command -v docker &>/dev/null; then
    if fix_permissions_docker; then
        echo ""
        echo -e "${GREEN}Migration complete!${NC}"
        echo "Your model cache is now ready for the non-root container."
        exit 0
    fi
fi

# Fallback to sudo if Docker failed
echo ""
echo -e "${YELLOW}Docker method failed, trying sudo...${NC}"
if fix_permissions_sudo; then
    echo ""
    echo -e "${GREEN}Migration complete!${NC}"
    echo "Your model cache is now ready for the non-root container."
    exit 0
fi

# If both methods failed
echo ""
echo -e "${RED}Failed to fix permissions!${NC}"
echo ""
echo "Manual steps:"
echo "1. Run the following command:"
echo "   sudo chown -R $CONTAINER_UID_GID $MODEL_CACHE_DIR"
echo "2. Or use Docker:"
echo "   docker run --rm --entrypoint chown --user 0:0 -v $MODEL_CACHE_DIR:/models $OT_HELPER_IMAGE -R $CONTAINER_UID_GID /models"
echo ""
exit 1
