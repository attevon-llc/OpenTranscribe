#!/bin/bash
# Shell face of gpu_slots.py: how many OpenTranscribe stacks a booked GPU holds, and of which kind.
# Sourced by the pipeline scheduler and the stack preflight; never run on its own.
#   gpu_slots_count <card>                    prints the slots (exit 3: card refused, 2: GPUs unreadable)
#   gpu_slots_layout <card>                   prints each slot's kind, own slots first: "own own lazy"
#   gpu_slots_check <card> <holders> [lazy]   exit 1 when <holders> stacks, [lazy] of them on the lazy
#                                             profile, do not fit the card's slots
#   gpu_slots_lazy_profile                    the engine profile a lazy slot runs
# Rules, the per-card slot size, the lazy slot and environment (OT_GPU_BOOKED, OT_GPU0_RELAY_REF,
# OT_ENGINE_SLOT_MIB): gpu_slots.py header.

_GPU_SLOTS_PY="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/gpu_slots.py"

gpu_slots_count() {
    python3 "$_GPU_SLOTS_PY" slots "$1"
}

gpu_slots_layout() {
    python3 "$_GPU_SLOTS_PY" layout "$1"
}

gpu_slots_check() {
    python3 "$_GPU_SLOTS_PY" check "$1" --holders "$2" --lazy "${3:-0}"
}

gpu_slots_lazy_profile() {
    python3 "$_GPU_SLOTS_PY" lazy-profile
}
