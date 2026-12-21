#!/bin/bash
# Step 3 of the chart test leg: as install-cpu.sh, on a k3d node built from k3s-gpu/Dockerfile with
# the NVIDIA runtime and device plugin, and exactly one GPU chosen by UUID: the node keeps only that
# card's device node (k3s-gpu/isolate-gpu.sh), asserted in the node and in the engine pod.
#
# Usage: OT_HELM_GPU_UUID=GPU-... deploy/helm/tests/install-gpu.sh --yes IMAGE...
#   OT_HELM_GPU_UUID  required: one UUID from `nvidia-smi --query-gpu=index,uuid --format=csv,noheader`;
#                     no index, no count, no `all`, never GPU 0, refused when a process holds it.
# Exit: 0 pass, 1 a step failed, 2 usage, 3 a precondition is not met. Every exit deletes the cluster.
set -euo pipefail
# shellcheck source=deploy/helm/tests/lib/cluster.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/cluster.sh"
# shellcheck source=deploy/helm/tests/lib/gpu.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/gpu.sh"
ht_parse_args "$@"
hg_require_uuid
hg_refuse_busy
HT_AFTER_INSTALL=hg_assert_engine_pod_gpu
HT_DURING_SMOKE=hg_assert_engine_on_gpu
ht_run gpu "$HT_CHART/ci/gpu-values.yaml" hg_build_node_image hg_assert_node_gpu
