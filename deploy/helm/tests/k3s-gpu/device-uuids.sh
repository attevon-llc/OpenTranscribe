#!/bin/sh
# One line per NVIDIA GPU device node in this container, "<node> <UUID>": the UUID of the driver's
# /proc/driver/nvidia/gpus entry with the node's device minor, "unknown" when no entry has it. A node
# is what a process opens to reach a card, so this lists every card the container can use, whatever
# nvidia-smi prints. Run by lib/gpu.sh in the k3d node (docker exec) and in the engine pod (kubectl
# exec), both through `sh -s` on stdin; POSIX sh, as the engine image has no bash.
set -eu
for dev in /dev/nvidia[0-9]*; do
    [ -e "$dev" ] || continue
    minor="${dev#/dev/nvidia}"
    uuid=unknown
    for info in /proc/driver/nvidia/gpus/*/information; do
        [ -r "$info" ] || continue
        if grep -Eq "^Device Minor:[[:space:]]+${minor}[[:space:]]*\$" "$info"; then
            uuid="$(sed -nE 's/^GPU UUID:[[:space:]]+([^[:space:]]+).*/\1/p' "$info")"
        fi
    done
    echo "$dev $uuid"
done
