#!/bin/bash
# Shell face of gpu_slots.py: how many OpenTranscribe stacks a booked GPU holds.
# Sourced by the pipeline scheduler and the stack preflight; never run on its own.
#   gpu_slots_count <card>            prints the slots (exit 3: card refused, 2: GPUs unreadable)
#   gpu_slots_check <card> <holders>  exit 1 when <holders> stacks exceed the card's slots
# Rules, the per-card slot size and environment (OT_GPU_BOOKED, OT_GPU0_RELAY_REF, OT_ENGINE_SLOT_MIB):
# gpu_slots.py header.

_GPU_SLOTS_PY="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/gpu_slots.py"

gpu_slots_count() {
    python3 "$_GPU_SLOTS_PY" slots "$1"
}

gpu_slots_check() {
    python3 "$_GPU_SLOTS_PY" check "$1" --holders "$2"
}
