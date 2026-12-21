# shellcheck shell=bash
# Shared steps of the chart installs (plan 14 "Test leg", inventory/kubernetes.md section 8): tools,
# host checks, one throwaway k3d cluster with a generated name and a label, a trap that removes only
# that cluster, the install, the smoke, `helm test` and the uninstall. Sourced by install-cpu.sh and
# install-gpu.sh; the functions are tested on stubbed tools by
# backend/tests/unit/tooling/test_helm_scripts.py.
#
# k3d v5.9.0 (https://k3d.io/v5.9.0/usage/commands/k3d_cluster_create/): `--timeout` rolls the cluster
# back when it is not ready in time, `--runtime-label` labels the node container, `--gpus` is passed to
# Docker as is. Helm 4 (https://helm.sh/docs/helm/helm_install/): `--wait` alone selects the watcher
# strategy and waits for every resource to be ready; `helm test` runs the chart's test pods
# (https://helm.sh/docs/topics/chart_tests/).
#
# Exit codes: 0 pass, 1 a step failed, 2 usage, 3 a precondition is not met (a tool, the host, a GPU).

HT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HT_REPO_ROOT="$(cd "$HT_DIR/../../.." && pwd)"
HT_CHART="$HT_REPO_ROOT/deploy/helm/opentranscribe"
HT_LABEL_KEY="org.opentranscribe.test"
HT_LABEL_VALUE="helm-chart"
HT_NAMESPACE="ot"
HT_RELEASE="ot"
# The Secret testSecret.create renders (opentranscribe.secretName in the chart's _helpers.tpl).
HT_SECRET="$HT_RELEASE-opentranscribe-test"
# shellcheck source=deploy/helm/tests/tool-versions.env
source "$HT_DIR/tool-versions.env"

HT_NAME=""
HT_RUN_DIR=""
HT_PF_PID=""
HT_NODE_IMAGE=""
HT_FAILED=1
HT_PORT=""
HT_K3D_IMAGE=""
HT_EXTRA_CREATE_ARGS=()
HT_IMAGES=()

ht_log() { echo "[helm-test] $*" >&2; }
ht_die() {
    local code="$1"
    shift
    echo "[helm-test] ERROR: $*" >&2
    exit "$code"
}

# The only names this harness creates, and so the only names it ever deletes.
ht_assert_name() {
    [[ "${1:-}" =~ ^ot-helm-(cpu|gpu)-[0-9a-f]{8}$ ]] || ht_die 2 "refusing cluster name '${1:-}'"
}

ht_new_name() {
    local kind="$1" hex
    hex="$(od -An -N4 -tx1 /dev/urandom | tr -d ' \n')"
    printf 'ot-helm-%s-%s\n' "$kind" "$hex"
}

# ht_require_tool NAME MAJOR INSTALL_LINE VERSION_OUTPUT_COMMAND...
ht_require_tool() {
    local name="$1" major="$2" install="$3" out found
    shift 3
    command -v "$name" >/dev/null 2>&1 || ht_die 3 "$name is not installed. Install: $install"
    out="$("$@" 2>/dev/null)" || ht_die 3 "$name did not report its version. Install: $install"
    found="$(grep -oE 'v[0-9]+\.[0-9]+\.[0-9]+' <<<"$out" | head -n 1)"
    [[ "${found#v}" == "$major".* ]] ||
        ht_die 3 "$name ${found:-<unknown>} is not major $major. Install: $install"
    ht_log "$name $found"
}

ht_require_tools() {
    command -v docker >/dev/null 2>&1 || ht_die 3 "docker is not installed. Install: $DOCKER_INSTALL"
    docker info >/dev/null 2>&1 || ht_die 3 "the Docker daemon is not reachable"
    ht_require_tool k3d "$K3D_MAJOR" "$K3D_INSTALL" k3d version
    ht_require_tool helm "$HELM_MAJOR" "$HELM_INSTALL" helm version --short
    ht_require_tool kubectl "$KUBECTL_MAJOR" "$KUBECTL_INSTALL" kubectl version --client
}

# vm.max_map_count is not namespaced: the k3d node has the host's value. Never set here.
ht_require_host() {
    local count
    count="$(sysctl -n vm.max_map_count 2>/dev/null || echo 0)"
    ((count >= MIN_MAX_MAP_COUNT)) ||
        ht_die 3 "vm.max_map_count is $count, the search service needs $MIN_MAX_MAP_COUNT: sudo sysctl -w vm.max_map_count=$MIN_MAX_MAP_COUNT"
}

# The model cache the cluster mounts read-only: provisioned, never downloaded here.
ht_model_cache() {
    local cache="${OT_HELM_MODEL_CACHE:-}"
    if [[ -z "$cache" ]]; then
        # shellcheck source=scripts/release-tests/lib/model-cache.sh
        source "$HT_REPO_ROOT/scripts/release-tests/lib/model-cache.sh"
        cache="$(mc_live_cache_dir)"
    fi
    [[ -s "$cache/engine/engine-provision.json" ]] ||
        ht_die 3 "no provisioned engine models in $cache (run ./scripts/ops/download-models.sh, or set OT_HELM_MODEL_CACHE)"
    printf '%s\n' "$cache"
}

ht_capture_failure() {
    local dir="${OT_HELM_LOG_DIR:-$HT_REPO_ROOT/.claude/tmp/helm-logs}/$HT_NAME" pod
    mkdir -p "$dir"
    [[ -s "${KUBECONFIG:-}" ]] || return 0
    timeout 60 kubectl get pods,events -A >"$dir/pods-events.txt" 2>&1 || true
    while read -r pod; do
        [[ -n "$pod" ]] || continue
        timeout 60 kubectl -n "$HT_NAMESPACE" describe "$pod" >"$dir/${pod##*/}.describe.txt" 2>&1 || true
        timeout 60 kubectl -n "$HT_NAMESPACE" logs "$pod" --all-containers >"$dir/${pod##*/}.log" 2>&1 || true
    done < <(timeout 60 kubectl -n "$HT_NAMESPACE" get pods -o name \
        --field-selector=status.phase!=Succeeded 2>/dev/null || true)
    ht_log "diagnostics in $dir"
}

# The trap. Set before the cluster exists; removes only what this run created.
ht_cleanup() {
    local rc=$? label
    trap - EXIT INT TERM
    ((rc == 0)) || HT_FAILED=1
    [[ -z "$HT_PF_PID" ]] || kill "$HT_PF_PID" 2>/dev/null || true
    if [[ -n "$HT_NAME" ]]; then
        ((HT_FAILED == 0)) || ht_capture_failure
        label="$(docker inspect --format "{{ index .Config.Labels \"$HT_LABEL_KEY\" }}" \
            "k3d-$HT_NAME-server-0" 2>/dev/null || true)"
        if [[ "$label" == "$HT_LABEL_VALUE" ]]; then
            ht_assert_name "$HT_NAME"
            timeout 300 k3d cluster delete "$HT_NAME" >&2 || ht_log "k3d cluster delete $HT_NAME failed"
        else
            ht_log "no labelled node container for $HT_NAME; nothing deleted"
        fi
    fi
    [[ -z "$HT_NODE_IMAGE" ]] || docker rmi "$HT_NODE_IMAGE" >/dev/null 2>&1 || true
    [[ -z "$HT_RUN_DIR" ]] || rm -rf "$HT_RUN_DIR"
    exit "$rc"
}

# ht_begin KIND: name, run directory and trap, before anything is created.
ht_begin() {
    local root="${OT_HELM_RUN_ROOT:-$HT_REPO_ROOT/.claude/tmp}"
    HT_NAME="$(ht_new_name "$1")"
    ht_assert_name "$HT_NAME"
    mkdir -p "$root"
    HT_RUN_DIR="$(mktemp -d "$root/helm-$HT_NAME.XXXX")"
    trap ht_cleanup EXIT
    trap 'exit 130' INT TERM
    ht_log "cluster $HT_NAME, run directory $HT_RUN_DIR"
}

# ht_use_node_image IMAGE [k3d args...]: the node image and extra create arguments of a leg.
ht_use_node_image() {
    HT_K3D_IMAGE="$1"
    shift
    HT_EXTRA_CREATE_ARGS=("$@")
}

# ht_create_cluster MODEL_CACHE [extra k3d args...]
ht_create_cluster() {
    local cache="$1"
    shift
    timeout 300 k3d cluster create "$HT_NAME" --servers 1 --agents 0 --no-lb \
        --image "${HT_K3D_IMAGE:-$K3S_IMAGE}" \
        --kubeconfig-update-default=false --kubeconfig-switch-context=false \
        --runtime-label "$HT_LABEL_KEY=$HT_LABEL_VALUE@server:0" \
        --k3s-arg "--disable=traefik@server:0" --k3s-arg "--disable=servicelb@server:0" \
        --k3s-arg "--disable=metrics-server@server:0" \
        --volume "$cache:/ot-models:ro@server:0" \
        --wait --timeout 180s "$@" || ht_die 1 "k3d cluster create failed"
    timeout 60 k3d kubeconfig write "$HT_NAME" --output "$HT_RUN_DIR/kubeconfig" >/dev/null ||
        ht_die 1 "k3d kubeconfig write failed"
    export KUBECONFIG="$HT_RUN_DIR/kubeconfig"
}

# ht_import_images VALUES IMAGE...: every first-party image the chart renders must be one the caller
# handed in (the leg tests the images the release built; it never pulls a first-party tag).
ht_import_images() {
    local values="$1" ref
    shift
    local -a given=("$@") rendered=()
    for ref in "${given[@]}"; do
        docker image inspect "$ref" >/dev/null 2>&1 || ht_die 3 "image $ref is not local"
    done
    mapfile -t rendered < <(timeout 120 helm template "$HT_RELEASE" "$HT_CHART" -f "$values" |
        sed -nE 's/^[[:space:]]*image:[[:space:]]*"?([^"[:space:]]+)"?.*/\1/p' | sort -u)
    for ref in "${rendered[@]}"; do
        [[ "$ref" == *davidamacey/opentranscribe-* ]] || continue
        grep -qxF "$ref" < <(printf '%s\n' "${given[@]}") ||
            ht_die 3 "the chart renders $ref, which was not handed in (build it, then pass it)"
    done
    timeout 1800 k3d image import "${given[@]}" -c "$HT_NAME" >&2 || ht_die 1 "k3d image import failed"
}

# The two claims the ci/ values name: ot-models-ro (the host cache's engine/ directory, read-only, a
# cluster object so the chart's pods stay free of hostPath) and ot-models (writable, k3s's local-path
# class). The read-only volume is <cache>/engine, as compose mounts it at /models/engine-shared, so the
# chart's link-models init container finds each set at /models/engine-shared/<set>
# (https://kubernetes.io/docs/concepts/storage/volumes/#hostpath).
ht_model_claims() {
    timeout 120 kubectl create namespace "$HT_NAMESPACE" >/dev/null || ht_die 1 "namespace"
    timeout 120 kubectl apply -n "$HT_NAMESPACE" -f - >/dev/null <<YAML || ht_die 1 "model claims"
apiVersion: v1
kind: PersistentVolume
metadata:
  name: $HT_NAME-models-ro
spec:
  capacity: {storage: 200Gi}
  accessModes: [ReadOnlyMany]
  persistentVolumeReclaimPolicy: Retain
  storageClassName: ""
  claimRef: {namespace: $HT_NAMESPACE, name: ot-models-ro}
  hostPath: {path: /ot-models/engine, type: Directory}
---
apiVersion: v1
kind: PersistentVolumeClaim
metadata: {name: ot-models-ro}
spec:
  accessModes: [ReadOnlyMany]
  storageClassName: ""
  volumeName: $HT_NAME-models-ro
  resources: {requests: {storage: 200Gi}}
---
apiVersion: v1
kind: PersistentVolumeClaim
metadata: {name: ot-models}
spec:
  accessModes: [ReadWriteOnce]
  storageClassName: local-path
  resources: {requests: {storage: 5Gi}}
YAML
}

ht_install() {
    local values="$1"
    timeout 1000 helm install "$HT_RELEASE" "$HT_CHART" -n "$HT_NAMESPACE" -f "$values" \
        --wait --timeout 15m || ht_die 1 "helm install failed"
}

# ht_port_forward: kubectl picks the local port (HT_PORT); read from its first output line, bounded.
# Not called in a command substitution: HT_PF_PID must reach the trap.
ht_port_forward() {
    local out="$HT_RUN_DIR/port-forward.log"
    kubectl port-forward -n "$HT_NAMESPACE" svc/frontend :8080 >"$out" 2>&1 &
    HT_PF_PID=$!
    local deadline=$((SECONDS + 30))
    until grep -q "^Forwarding from 127.0.0.1:" "$out" 2>/dev/null; do
        ((SECONDS < deadline)) || ht_die 1 "kubectl port-forward did not start within 30 s"
        sleep 1
    done
    HT_PORT="$(sed -nE 's/^Forwarding from 127\.0\.0\.1:([0-9]+).*/\1/p' "$out" | head -n 1)"
}

# The chart sets no ENVIRONMENT, so the backend runs hardened and creates the admin with the Secret's
# random INITIAL_ADMIN_PASSWORD (backend/app/initial_data.py), not a development default. Printed only
# to the caller's command substitution, never logged.
ht_admin_password() {
    local encoded
    encoded="$(timeout 30 kubectl -n "$HT_NAMESPACE" get secret "$HT_SECRET" \
        -o jsonpath='{.data.INITIAL_ADMIN_PASSWORD}')" || ht_die 1 "cannot read secret $HT_SECRET"
    [[ -n "$encoded" ]] || ht_die 1 "secret $HT_SECRET has no INITIAL_ADMIN_PASSWORD"
    base64 -d <<<"$encoded" || ht_die 1 "INITIAL_ADMIN_PASSWORD of $HT_SECRET is not base64"
}

# ht_smoke_checks FILE_UUID: the transcript has segments and a speaker, and a search for one of its
# words returns the file. A speaker is a segment's speaker_id: the API fills speaker_label with
# "Unknown Speaker" on a segment no speaker was attributed to, so a label proves nothing.
# Indexing is a follow-on task, so search is polled 20 x 3 s as the other
# scenarios do (scripts/release-tests/test-fresh-install.sh); an empty index still fails, with the
# last answer.
ht_smoke_checks() {
    local fid="$1" segments parsed segs speakers word results="" try
    segments="$(ac_get_segments "$fid")" || ht_die 1 "cannot read the segments of $fid"
    parsed="$(python3 -c '
import json, re, sys
d = json.load(sys.stdin)
segs = d if isinstance(d, list) else d.get("transcript_segments") or d.get("segments") or []
speakers = {s.get("speaker_id") for s in segs} - {None}
words = [w for s in segs for w in re.findall(r"[A-Za-z]{5,}", s.get("text") or "")]
print(len(segs), len(speakers), words[0] if words else "")' <<<"$segments")" ||
        ht_die 1 "the segments of $fid are not JSON: ${segments:0:300}"
    read -r segs speakers word <<<"$parsed"
    ((segs >= 1)) || ht_die 1 "no transcript segments for $fid"
    ((speakers >= 1)) || ht_die 1 "no speaker in the $segs segments of $fid"
    [[ -n "$word" ]] || ht_die 1 "the transcript has no word to search for"
    for try in $(seq 1 20); do
        results="$(ac_search "$word" 2>&1)" || true
        grep -qF "$fid" <<<"$results" && return 0
        ((try == 20)) || sleep 3
    done
    ht_die 1 "search for '$word' did not return $fid in 20 tries over 60 s; last answer: ${results:0:500}"
}

# The smoke: upload one clip through the API, wait for completed, assert segments, a speaker and a
# search hit. Reuses scripts/release-tests/lib/api-client.sh unchanged.
ht_smoke() {
    local port="$1" media fid password
    # shellcheck source=scripts/release-tests/lib/api-client.sh
    source "$HT_REPO_ROOT/scripts/release-tests/lib/api-client.sh"
    timeout 600 "$HT_REPO_ROOT/scripts/release-tests/provision-test-media.sh" >&2 || ht_die 3 "test media"
    media="$(find "${TEST_MEDIA_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/opentranscribe/test-media}" \
        -maxdepth 1 -type f \( -name '*.mp3' -o -name '*.wav' -o -name '*.m4a' \) | sort | head -n 1)"
    [[ -n "$media" ]] || ht_die 3 "no audio clip in the test media directory"
    export API_BASE="http://127.0.0.1:$port/api" API_TIMEOUT=10
    password="${OT_HELM_ADMIN_PASSWORD:-}"
    [[ -n "$password" ]] || password="$(ht_admin_password)"
    ac_login "${OT_HELM_ADMIN_EMAIL:-admin@example.com}" "$password"
    fid="$(ac_upload_file "$media")" || ht_die 1 "upload refused"
    ac_wait_for_file_status "$fid" "${OT_HELM_JOB_TIMEOUT_S:-900}"
    ht_smoke_checks "$fid"
    printf '%s\n' "$fid"
}

# Helm deletes with background cascading by default: the Deployments and StatefulSets go at once and
# their pods (30 s grace) and the StatefulSets' claims (removed after their pods) linger as
# Terminating, labelled with the release. `--cascade foreground` with `--wait` returns once the
# owners' dependents are gone (https://helm.sh/docs/helm/helm_uninstall/,
# https://kubernetes.io/docs/concepts/architecture/garbage-collection/), and `kubectl wait
# --for=delete` bounds the claims' removal (https://kubernetes.io/docs/reference/kubectl/generated/kubectl_wait/).
# A selector that matches nothing makes some kubectl versions exit non-zero, so the wait only
# delays: the listing after it is the check.
ht_test_and_uninstall() {
    local left selector="app.kubernetes.io/instance=$HT_RELEASE"
    timeout 600 helm test "$HT_RELEASE" -n "$HT_NAMESPACE" || ht_die 1 "helm test failed"
    timeout 600 helm uninstall "$HT_RELEASE" -n "$HT_NAMESPACE" --wait --cascade foreground ||
        ht_die 1 "helm uninstall failed"
    timeout 200 kubectl wait --for=delete pod,pvc -n "$HT_NAMESPACE" -l "$selector" --timeout=180s \
        >&2 || ht_log "kubectl wait --for=delete did not confirm; listing what is left"
    left="$(timeout 60 kubectl get all,pvc,configmap,secret -n "$HT_NAMESPACE" \
        -l "$selector" -o name 2>/dev/null)"
    [[ -z "$left" ]] || ht_die 1 "uninstall left: $left"
}

# ht_parse_args "$@": --yes is required, the rest are the images to load.
ht_parse_args() {
    HT_IMAGES=()
    local yes=false arg
    for arg in "$@"; do
        case "$arg" in
            --yes) yes=true ;;
            -h | --help) ht_die 2 "usage: $0 --yes IMAGE... (the first-party images the release built)" ;;
            -*) ht_die 2 "unknown option $arg" ;;
            *) HT_IMAGES+=("$arg") ;;
        esac
    done
    [[ "$yes" == true ]] || ht_die 2 "creates and deletes a k3d cluster: pass --yes"
    ((${#HT_IMAGES[@]})) || ht_die 2 "pass the images to load (k3d image import)"
}

# ht_run KIND VALUES [pre-create hook] [post-create hook]: the whole leg. Hooks run after the trap is set.
ht_run() {
    local kind="$1" values="$2" pre="${3:-}" post="${4:-}" cache
    ht_require_tools
    ht_require_host
    cache="$(ht_model_cache)"
    ht_begin "$kind"
    [[ -z "$pre" ]] || "$pre"
    ht_create_cluster "$cache" "${HT_EXTRA_CREATE_ARGS[@]}"
    [[ -z "$post" ]] || "$post"
    ht_model_claims
    ht_import_images "$values" "${HT_IMAGES[@]}"
    ht_install "$values"
    [[ -z "${HT_AFTER_INSTALL:-}" ]] || "$HT_AFTER_INSTALL"
    ht_port_forward
    ht_smoke "$HT_PORT" >/dev/null
    [[ -z "${HT_DURING_SMOKE:-}" ]] || "$HT_DURING_SMOKE"
    ht_test_and_uninstall
    HT_FAILED=0
    ht_log "PASS: $kind install"
}
