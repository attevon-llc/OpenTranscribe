#!/bin/bash
# Shell face of port_blocks.py: the one registry of --port-offset blocks for parallel stacks.
# Sourced by the pipeline scheduler and the release legs; never run on its own.
#   port_block_offset <block>   prints the offset (exit 2: unknown block)
#   port_block_probe <block>    exit 1 and names each port of the block already bound on this host
# Blocks and the overlap check: port_blocks.py header; `python3 scripts/lib/port_blocks.py check`.

_PORT_BLOCKS_PY="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/port_blocks.py"

port_block_offset() {
    python3 "$_PORT_BLOCKS_PY" offset "$1"
}

port_block_probe() {
    python3 "$_PORT_BLOCKS_PY" probe "$1"
}
