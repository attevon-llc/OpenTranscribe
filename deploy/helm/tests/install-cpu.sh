#!/bin/bash
# Step 2 of the chart test leg: a throwaway k3d cluster, the chart with ci/cpu-values.yaml, the smoke,
# `helm test`, uninstall. Run by Scenario H of scripts/release/65-rehearse.sh (CPU first, then GPU).
#
# Usage: deploy/helm/tests/install-cpu.sh --yes IMAGE...
#   IMAGE  every first-party image the chart renders, built locally (k3d image import; never pulled)
# Env: OT_HELM_MODEL_CACHE (default: the main checkout's models/), OT_HELM_JOB_TIMEOUT_S (default 900,
#      bound not measured: inventory/kubernetes.md question 5), OT_HELM_LOG_DIR (failure diagnostics).
# Exit: 0 pass, 1 a step failed, 2 usage, 3 a precondition is not met. Every exit deletes the cluster.
set -euo pipefail
# shellcheck source=deploy/helm/tests/lib/cluster.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/cluster.sh"
ht_parse_args "$@"
ht_run cpu "$HT_CHART/ci/cpu-values.yaml"
