# shellcheck shell=bash
# GPU selection for install-gpu.sh (plan 14 "GPU selection is by UUID, and it is asserted"). One UUID
# from OT_HELM_GPU_UUID: no index, no count, no `all`, never GPU 0. The coordinator reserves the card
# (host lock) before the script starts; these checks refuse a card that is not free anyway. Each is a
# function with a unit test on stubbed nvidia-smi, docker and k3d (test_helm_scripts.py).

HG_MINOR=""
HG_UUID_RE='^GPU-[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$'

# Exactly one well-formed UUID, present on this host, and not GPU 0's.
hg_require_uuid() {
    local uuid="${OT_HELM_GPU_UUID:-}" listing index host_uuid found=""
    command -v nvidia-smi >/dev/null 2>&1 || ht_die 3 "nvidia-smi is not installed. Install: $NVIDIA_SMI_INSTALL"
    [[ "$uuid" =~ $HG_UUID_RE ]] ||
        ht_die 3 "OT_HELM_GPU_UUID must be one GPU UUID (nvidia-smi --query-gpu=index,uuid --format=csv,noheader), got '${uuid}'"
    listing="$(nvidia-smi --query-gpu=index,uuid --format=csv,noheader)" || ht_die 3 "nvidia-smi failed"
    while IFS=', ' read -r index host_uuid; do
        [[ "$host_uuid" == "$uuid" ]] || continue
        [[ "$index" != 0 ]] || ht_die 3 "$uuid is GPU 0, which this project never uses"
        found="$index"
    done <<<"$listing"
    [[ -n "$found" ]] || ht_die 3 "$uuid is not a GPU of this host"
    ht_log "GPU $uuid (nvidia-smi index $found, for the record only)"
}

# A process already on the card refuses the run.
hg_refuse_busy() {
    local apps
    apps="$(nvidia-smi --query-compute-apps=gpu_uuid --format=csv,noheader)" || ht_die 3 "nvidia-smi failed"
    if grep -qxF "$OT_HELM_GPU_UUID" <<<"$apps"; then
        ht_die 3 "GPU $OT_HELM_GPU_UUID is busy (a compute process holds it); free or reserve another card"
    fi
}

# The node image from k3s-gpu/Dockerfile, tagged with a hash of its build context and removed by the trap.
hg_build_node_image() {
    local ctx="$HT_DIR/k3s-gpu" hash
    hash="$(cat "$ctx/Dockerfile" "$ctx/device-plugin.yaml" "$ctx/isolate-gpu.sh" "$HT_DIR/tool-versions.env" |
        sha256sum | cut -c1-12)"
    HT_NODE_IMAGE="ot-k3s-gpu:$K3S_TAG-$hash-${HT_NAME##*-}"
    timeout 1800 docker build --quiet -t "$HT_NODE_IMAGE" "$ctx" >/dev/null || ht_die 1 "the GPU node image did not build"
    # k3d passes --gpus to Docker as is; Docker's device request takes the UUID quoted. k3d makes the
    # node privileged, which gives it every card's device node whatever --gpus says: the node's
    # isolate-gpu.sh removes all but this UUID's before k3s starts, and refuses to start without it.
    ht_use_node_image "$HT_NODE_IMAGE" --gpus "\"device=$OT_HELM_GPU_UUID\"" \
        --env "OT_NODE_GPU_UUID=$OT_HELM_GPU_UUID@server:0"
}

# hg_require_one_device WHERE LISTING: the output of k3s-gpu/device-uuids.sh is exactly one device
# node, and it is the given UUID's; sets HG_MINOR to its device minor. In the node (privileged, so
# its device cgroup allows every device) a device node is what reaches a card, so this holds
# whatever nvidia-smi prints.
hg_require_one_device() {
    local where="$1" listing="$2"
    [[ "$listing" =~ ^/dev/nvidia([0-9]+)\ ${OT_HELM_GPU_UUID}$ ]] ||
        ht_die 1 "$where has the GPU device nodes '${listing//$'\n'/, }', expected exactly one, of $OT_HELM_GPU_UUID"
    HG_MINOR="${BASH_REMATCH[1]}"
}

# Inside the node: nvidia-smi lists exactly the given UUID, the node holds that card's device node
# and no other, and the device plugin advertises one nvidia.com/gpu. The device nodes are listed again
# after the plugin and the NVIDIA runtime have run, so neither can have brought another card back.
hg_assert_node_gpu() {
    local node="k3d-$HT_NAME-server-0" seen
    seen="$(timeout 60 docker exec "$node" nvidia-smi --query-gpu=uuid --format=csv,noheader 2>/dev/null || true)"
    [[ "$seen" == "$OT_HELM_GPU_UUID" ]] ||
        ht_die 1 "the node sees '${seen//$'\n'/, }', expected exactly $OT_HELM_GPU_UUID"
    hg_require_one_device "the node" "$(hg_node_devices "$node")"
    timeout 200 kubectl wait node --all --for=jsonpath='{.status.allocatable.nvidia\.com/gpu}'=1 \
        --timeout=180s >/dev/null || ht_die 1 "the device plugin did not advertise one nvidia.com/gpu"
    hg_require_one_device "the node, after the device plugin started," "$(hg_node_devices "$node")"
}

hg_node_devices() {
    timeout 60 docker exec -i "$1" sh -s <"$HT_DIR/k3s-gpu/device-uuids.sh" 2>/dev/null || true
}

# After the install, before any job: nvidia-smi in the engine pod lists exactly the given UUID, and
# the device cgroup the NVIDIA runtime gave the engine container allows that card's device node and
# no other card's (lib/oci_gpu_rules.py on the container's runc config.json in the node). A pod is
# not privileged: its /dev can hold nodes of other cards (NVML creates them), and the cgroup is what
# keeps it from opening them.
hg_assert_engine_pod_gpu() {
    local target="deploy/$HT_RELEASE-opentranscribe-engine" seen id rules
    [[ "${HG_MINOR:-}" =~ ^[0-9]+$ ]] || ht_die 1 "the card's device minor is unknown (node check not run)"
    seen="$(timeout 60 kubectl -n "$HT_NAMESPACE" exec "$target" -c engine -- \
        nvidia-smi --query-gpu=uuid --format=csv,noheader 2>/dev/null || true)"
    [[ "$seen" == "$OT_HELM_GPU_UUID" ]] ||
        ht_die 1 "the engine pod sees '${seen//$'\n'/, }', expected exactly $OT_HELM_GPU_UUID"
    id="$(timeout 60 kubectl -n "$HT_NAMESPACE" get pods \
        -l "app.kubernetes.io/instance=$HT_RELEASE,app.kubernetes.io/component=engine" \
        -o jsonpath='{.items[*].status.containerStatuses[?(@.name=="engine")].containerID}' 2>/dev/null || true)"
    id="${id#containerd://}"
    [[ "$id" =~ ^[0-9a-f]{64}$ ]] || ht_die 1 "the engine pod has no single engine container ('$id')"
    rules="$(timeout 60 docker exec "k3d-$HT_NAME-server-0" \
        cat "/run/k3s/containerd/io.containerd.runtime.v2.task/k8s.io/$id/config.json" 2>/dev/null |
        python3 "$HT_DIR/lib/oci_gpu_rules.py" 2>/dev/null || true)"
    [[ "$rules" == "195:$HG_MINOR" ]] ||
        ht_die 1 "the engine pod's device cgroup allows the GPU nodes '${rules//$'\n'/, }', expected exactly 195:$HG_MINOR ($OT_HELM_GPU_UUID)"
}

# During the smoke: the engine reports a GPU, and the host shows a process on that UUID.
hg_assert_engine_on_gpu() {
    timeout 60 kubectl -n "$HT_NAMESPACE" exec deploy/"$HT_RELEASE"-opentranscribe-engine -c engine -- \
        ot-engine healthcheck --ready >&2 || ht_die 1 "the engine is not ready on the GPU"
    grep -qF "$OT_HELM_GPU_UUID" <<<"$(nvidia-smi --query-compute-apps=gpu_uuid,process_name --format=csv,noheader)" ||
        ht_die 1 "no process on $OT_HELM_GPU_UUID during the job"
}
