#!/bin/bash
# Shared host helpers: command_exists and get_dir_size. Shipped (release-manifest.txt,
# offline package).

[[ -n "${_OT_HOST_SH_LOADED:-}" ]] && return 0
_OT_HOST_SH_LOADED=1

# command_exists NAME: succeed when NAME is on PATH.
command_exists() {
    command -v "$1" >/dev/null 2>&1
}

# get_dir_size DIR: human-readable size of DIR, "0" when it cannot be read.
get_dir_size() {
    du -sh "$1" 2>/dev/null | cut -f1 || echo "0"
}
