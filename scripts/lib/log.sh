#!/bin/bash
# Shared logging helpers: colours, print_*, die. Shipped (release-manifest.txt, offline package).
#
# Source it path-robustly from a script in scripts/:
#   # shellcheck source=scripts/lib/log.sh
#   source "$(dirname "${BASH_SOURCE[0]}")/lib/log.sh"
#
# A shipped script may source it because it is a release-manifest.txt row and is copied into the
# offline package. Only setup-opentranscribe.sh (downloaded and run alone) and files baked into an
# image without scripts/ (backend/docker/ffmpeg.sh) cannot, and keep their own copies.
#
# Output format matches what the dev scripts used before this lib existed:
# every print_* writes to stdout as "[LEVEL] message", except print_error (and so die), which
# writes to stderr so an error never lands in a value a caller captures with `$(...)`.

[[ -n "${_OT_LOG_SH_LOADED:-}" ]] && return 0
_OT_LOG_SH_LOADED=1

# These are consumed by the sourcing script, not by this file.
# shellcheck disable=SC2034
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
# shellcheck disable=SC2034
CYAN='\033[0;36m'
NC='\033[0m'

print_info() { echo -e "${BLUE}[INFO]${NC} $1"; }
print_success() { echo -e "${GREEN}[SUCCESS]${NC} $1"; }
print_error() { echo -e "${RED}[ERROR]${NC} $1" >&2; }
print_warning() { echo -e "${YELLOW}[WARNING]${NC} $1"; }

print_header() {
    echo -e "${CYAN}========================================${NC}"
    echo -e "${CYAN}$1${NC}"
    echo -e "${CYAN}========================================${NC}"
}

# die MESSAGE [EXIT_CODE]: print an error and exit (default 1).
die() {
    print_error "$1"
    exit "${2:-1}"
}
