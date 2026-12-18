# shellcheck shell=bash
# GPU selection for install-gpu.sh (plan 14 "GPU selection is by UUID, and it is asserted"). One UUID
# from OT_HELM_GPU_UUID: no index, no count, no `all`, never GPU 0. The coordinator reserves the card
# (host lock) before the script starts; these checks refuse a card that is not free anyway. Each is a
# function with a unit test on stubbed nvidia-smi, docker and k3d (test_helm_scripts.py).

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
    hash="$(cat "$ctx/Dockerfile" "$ctx/device-plugin.yaml" "$HT_DIR/tool-versions.env" | sha256sum | cut -c1-12)"
    HT_NODE_IMAGE="ot-k3s-gpu:$K3S_TAG-$hash-${HT_NAME##*-}"
    timeout 1800 docker build --quiet -t "$HT_NODE_IMAGE" \
        --build-arg "K3S_IMAGE=$K3S_IMAGE" --build-arg "CUDA_BASE_IMAGE=$CUDA_BASE_IMAGE" \
        "$ctx" >/dev/null || ht_die 1 "the GPU node image did not build"
    # k3d passes --gpus to Docker as is; Docker's device request takes the UUID quoted.
    ht_use_node_image "$HT_NODE_IMAGE" --gpus "\"device=$OT_HELM_GPU_UUID\""
}

# Inside the node: exactly one GPU, and it is the given UUID.
hg_assert_node_gpu() {
    local seen
    seen="$(timeout 60 docker exec "k3d-$HT_NAME-server-0" nvidia-smi --query-gpu=uuid --format=csv,noheader 2>/dev/null || true)"
    [[ "$seen" == "$OT_HELM_GPU_UUID" ]] ||
        ht_die 1 "the node sees '${seen//$'\n'/, }', expected exactly $OT_HELM_GPU_UUID"
    timeout 200 kubectl wait node --all --for=jsonpath='{.status.allocatable.nvidia\.com/gpu}'=1 \
        --timeout=180s >/dev/null || ht_die 1 "the device plugin did not advertise one nvidia.com/gpu"
}

# During the smoke: the engine reports a GPU, and the host shows a process on that UUID.
hg_assert_engine_on_gpu() {
    timeout 60 kubectl -n "$HT_NAMESPACE" exec deploy/"$HT_RELEASE"-opentranscribe-engine -c engine -- \
        ot-engine healthcheck --ready >&2 || ht_die 1 "the engine is not ready on the GPU"
    grep -qF "$OT_HELM_GPU_UUID" <<<"$(nvidia-smi --query-compute-apps=gpu_uuid,process_name --format=csv,noheader)" ||
        ht_die 1 "no process on $OT_HELM_GPU_UUID during the job"
}
