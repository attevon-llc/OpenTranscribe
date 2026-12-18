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
# Set OT_LOG_TAG before sourcing (or at any time) to relabel one script's output: print_* then print
# "[TAG] message" instead of "[INFO] message", and die prints the plain line "TAG: message". Set
# OT_DIE_EXIT to change die's default exit status (1).
#
# Output format matches what the dev scripts used before this lib existed:
# every print_* writes to stdout as "[LEVEL] message", except print_error (and so die), which
# writes to stderr so an error never lands in a value a caller captures with `$(...)`.

[[ -n "${_OT_LOG_SH_LOADED:-}" ]] && return 0
_OT_LOG_SH_LOADED=1

# These are consumed by the sourcing script, not by this file.
# shellcheck disable=SC2034 # the colours are consumed by the sourcing script, not by this file
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
# shellcheck disable=SC2034 # the colours are consumed by the sourcing script, not by this file
CYAN='\033[0;36m'
BOLD='\033[1m'
NC='\033[0m'

print_info() { echo -e "${BLUE}[${OT_LOG_TAG:-INFO}]${NC} $1"; }
print_success() { echo -e "${GREEN}[${OT_LOG_TAG:-SUCCESS}]${NC} $1"; }
print_error() { echo -e "${RED}[${OT_LOG_TAG:-ERROR}]${NC} $1" >&2; }
print_warning() { echo -e "${YELLOW}[${OT_LOG_TAG:-WARNING}]${NC} $1"; }

print_header() {
    echo -e "\n${CYAN}================================================================${NC}"
    echo -e "${CYAN}  $1${NC}"
    echo -e "${CYAN}================================================================${NC}\n"
}

# The tagged stderr family of the release drivers: "[$OT_LOG_TAG] msg" with a status mark, all on
# stderr so a --json verdict on stdout stays machine-parseable. Set OT_LOG_TAG first.
tag_log() { echo -e "${BLUE}[${OT_LOG_TAG}]${NC} $*" >&2; }
tag_ok() { echo -e "${GREEN}[${OT_LOG_TAG}] ✓${NC} $*" >&2; }
tag_warn() { echo -e "${YELLOW}[${OT_LOG_TAG}] ⚠${NC} $*" >&2; }
tag_err() { echo -e "${RED}${BOLD}[${OT_LOG_TAG}] ✗${NC} $*" >&2; }

# The plain stderr pair used by the release-test and PKI drivers: "error: msg" in red, and an
# unlabelled note (the caller adds its own colours).
log_error() { echo -e "${RED}error:${NC} $*" >&2; }
log_note() { echo -e "$*" >&2; }

# die MESSAGE [EXIT_CODE]: print an error and exit (default $OT_DIE_EXIT, else 1).
die() {
    if [[ -n "${OT_LOG_TAG:-}" ]]; then
        echo "${OT_LOG_TAG}: $1" >&2
    else
        print_error "$1"
    fi
    exit "${2:-${OT_DIE_EXIT:-1}}"
}
