#!/bin/bash
# Shared TCP port probe for the dev and test scripts. Not shipped.

[[ -n "${_OT_PORT_SH_LOADED:-}" ]] && return 0
_OT_PORT_SH_LOADED=1

# port_open PORT [HOST]: succeed when a TCP connection to HOST (default localhost) opens within
# 2 seconds. The timeout keeps a filtered port from hanging the caller.
port_open() {
    timeout 2 bash -c 'exec 3<>"/dev/tcp/$0/$1"' "${2:-localhost}" "$1" 2>/dev/null
}
