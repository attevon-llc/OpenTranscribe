#!/bin/bash
# Leaves the k3d node exactly one GPU, the one OT_NODE_GPU_UUID names, before k3s starts.
#
# Why: k3d starts every node container privileged (k3d v5.9.0, in its Docker runtime translation:
# "They have to run in privileged mode"), and Docker gives a privileged container a device node for
# every host device. `--gpus device=<uuid>` still selects which driver files the NVIDIA toolkit
# injects, but /dev/nvidia<N> of every other card is there too, so nvidia-smi, the device plugin and
# the runtime inside the node all see every GPU of the host. This is the step nvkind runs for the
# same reason on kind nodes (NVIDIA nvkind, its node setup: PatchProcDriverNvidia and
# removeDeviceNodes): keep the driver from recreating device nodes (ModifyDeviceFiles: 0 in
# /proc/driver/nvidia/params), then delete the device nodes of every other card. Unlike nvkind it maps
# the card by UUID to its device minor through /proc/driver/nvidia/gpus/*/information: the minor is
# not the nvidia-smi index (on the release host the card at index 1 is /dev/nvidia2).
#
# Not a security boundary (nvkind's published threat model, item 3): root in the privileged node, or a
# privileged pod, can mknod the nodes again. It stops every ordinary path (NVML, the device plugin,
# the NVIDIA runtime, nvidia-modprobe) from reaching another card. Any doubt exits 1, which stops the
# node before k3s starts.
#
# Installed as /bin/k3d-entrypoint-ot-gpu.sh: k3d's own entrypoint runs every
# /bin/k3d-entrypoint-*.sh before k3s, with no arguments; when k3d keeps the image's entrypoint, this
# script is it, and execs k3s with the arguments it was given. OT_GPU_ISOLATE_ROOT is a test prefix
# for /dev, /proc and /sys (test_helm_scripts.py); unset in the node.
set -euo pipefail

root="${OT_GPU_ISOLATE_ROOT:-}"
uuid="${OT_NODE_GPU_UUID:-}"
uuid_re='^GPU-[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$'

# The node image holds no scripts/lib/log.sh (its build context is this directory), so the script
# carries its own two helpers, prefixed as lib/cluster.sh's ht_log and ht_die are.
iso_log() { echo "ot-gpu-isolate: $*" >&2; }
iso_die() {
    iso_log "ERROR: $*"
    exit 1
}

[[ "$uuid" =~ $uuid_re ]] || iso_die "OT_NODE_GPU_UUID must be one GPU UUID, got '${uuid}'"

# The card's device minor and PCI address, from the driver's entry for that UUID: exactly one.
minor=""
bus=""
matches=0
for info in "$root"/proc/driver/nvidia/gpus/*/information; do
    [[ -r "$info" ]] || continue
    grep -qE "^GPU UUID:[[:space:]]+${uuid}\$" "$info" || continue
    matches=$((matches + 1))
    minor="$(sed -nE 's/^Device Minor:[[:space:]]+([0-9]+)[[:space:]]*$/\1/p' "$info")"
    bus="$(sed -nE 's/^Bus Location:[[:space:]]+([0-9a-fA-F:.]+)[[:space:]]*$/\1/p' "$info")"
done
((matches == 1)) || iso_die "found $matches driver entries for $uuid under /proc/driver/nvidia/gpus, expected 1"
[[ "$minor" =~ ^[0-9]+$ && -n "$bus" ]] || iso_die "no device minor or bus location for $uuid"
bus="${bus,,}"

# Keep the driver from recreating a removed node. The toolkit (>= 1.19) already masks the file in a
# container it injects into; otherwise mask it here, as nvkind does for older toolkits.
params="$root/proc/driver/nvidia/params"
[[ -r "$params" ]] || iso_die "cannot read $params"
if grep -qx 'ModifyDeviceFiles: 1' "$params"; then
    mkdir -p "$root/run"
    sed 's/^ModifyDeviceFiles: 1$/ModifyDeviceFiles: 0/' "$params" >"$root/run/ot-gpu-params"
    mount --bind "$root/run/ot-gpu-params" "$params" || iso_die "cannot mask $params"
fi
grep -qx 'ModifyDeviceFiles: 0' "$params" || iso_die "$params does not read ModifyDeviceFiles: 0"

# A node may be a bind mount (the toolkit's injection) over Docker's privileged copy: unmount
# every layer, then remove it.
remove_node() {
    while mountpoint -q "$1" 2>/dev/null; do umount "$1" || iso_die "cannot unmount $1"; done
    rm -f "$1" || iso_die "cannot remove $1"
    removed+=("${1#"$root"}")
}

removed=()
for dev in "$root"/dev/nvidia[0-9]*; do
    [[ -e "$dev" ]] || continue
    [[ "$dev" == "$root/dev/nvidia$minor" ]] || remove_node "$dev"
done

# DRM nodes (card*, renderD*) of every other card: kept only when sysfs says they are this card's.
for dev in "$root"/dev/dri/card* "$root"/dev/dri/renderD*; do
    [[ -e "$dev" ]] || continue
    owner="$(readlink -f "$root/sys/class/drm/${dev##*/}/device" 2>/dev/null || true)"
    owner="${owner##*/}"
    [[ "${owner,,}" == "$bus" ]] || remove_node "$dev"
done
for link in "$root"/dev/dri/by-path/*; do
    [[ -e "$link" || -L "$link" ]] || continue
    [[ "${link##*/}" == "pci-$bus-"* ]] || rm -f "$link"
done

left=()
for dev in "$root"/dev/nvidia[0-9]*; do
    if [[ -e "$dev" ]]; then left+=("${dev#"$root"}"); fi
done
[[ "${left[*]:-}" == "/dev/nvidia$minor" ]] ||
    iso_die "after isolation the node has '${left[*]:-none}', expected /dev/nvidia$minor"
iso_log "kept $uuid (/dev/nvidia$minor, $bus); removed ${removed[*]:-nothing}"

(($# == 0)) || exec /bin/k3s "$@"
