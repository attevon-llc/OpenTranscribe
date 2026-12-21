#!/bin/bash
# Step 1 of the chart test leg (plan 14 "Test leg"): static checks from pinned images, no cluster.
#   1. helm lint --strict for every values file (Helm 3, inside chart-testing v3.15.0)
#   2. helm template for every values file into kubeconform -strict at the cluster's version (R6)
#   3. values.schema.json rejects an unknown key in each ci/ file
#   4. ct lint (the version-increment check only with --check-version-increment, as CI does on PRs)
#   5. trivy config: no HIGH or CRITICAL misconfiguration in the rendered chart
#   6. check_parity.py: the chart against the resolved compose standard chain
# Runs the tools from tool-versions.env's images, the way the hadolint hook does; installs nothing.
#
# Usage: deploy/helm/tests/static.sh [--check-version-increment TARGET_BRANCH]
#   (needs the repository's git history and origin/TARGET_BRANCH; CI passes it on pull requests)
# Docs: https://helm.sh/docs/helm/helm_lint/, https://github.com/helm/chart-testing/blob/v3.15.0/doc/ct_lint.md,
#       https://github.com/yannh/kubeconform/tree/v0.8.0#usage, https://trivy.dev/v0.76/docs/target/config/
# Exit: 0 every check passed, 1 a check failed, 2 usage, 3 Docker or Python with PyYAML is missing.
set -euo pipefail

TESTS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$TESTS_DIR/../../.." && pwd)"
CHART_REL="deploy/helm/opentranscribe"
# shellcheck source=deploy/helm/tests/tool-versions.env
source "$TESTS_DIR/tool-versions.env"

CT_VERSION_FLAGS=(--check-version-increment=false)
case "${1:-}" in
    "") ;;
    --check-version-increment)
        [[ -n "${2:-}" ]] || {
            echo "usage: $0 [--check-version-increment TARGET_BRANCH]" >&2
            exit 2
        }
        CT_VERSION_FLAGS=(--check-version-increment=true --target-branch "$2")
        ;;
    *)
        echo "usage: $0 [--check-version-increment TARGET_BRANCH]" >&2
        exit 2
        ;;
esac

command -v docker >/dev/null 2>&1 || {
    echo "static: docker is required (the tools run from pinned images). Install: $DOCKER_INSTALL" >&2
    exit 3
}
docker info >/dev/null 2>&1 || {
    echo "static: the Docker daemon is not reachable" >&2
    exit 3
}
PYTHON="${OT_HELM_PYTHON:-$REPO_ROOT/backend/venv/bin/python}"
[[ -x "$PYTHON" ]] || PYTHON="$(command -v python3 || true)"
if [[ -z "$PYTHON" ]] || ! "$PYTHON" -c 'import yaml' 2>/dev/null; then
    echo "static: check_parity.py needs Python 3 with PyYAML (backend/venv, or the distribution's python3-yaml)" >&2
    exit 3
fi

WORK="$(mktemp -d "${TMPDIR:-/tmp}/ot-helm-static.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT
failures=()
ARGS=()

in_image() {
    local image="$1"
    shift
    timeout 600 docker run --rm --network host --user "$(id -u):$(id -g)" -e HOME=/tmp \
        -v "$REPO_ROOT:/repo:ro" -v "$WORK:/work" -w /repo "$image" "$@"
}
run_check() {
    local name="$1"
    shift
    echo "== $name" >&2
    if "$@"; then echo "   ok" >&2; else
        echo "   FAILED: $name" >&2
        failures+=("$name")
    fi
}

# Values sets: the defaults need one of existingSecret or testSecret.create (the schema's oneOf).
VALUE_SETS=(default scale ci-cpu ci-gpu)
set_args() {
    case "$1" in
        default) ARGS=(--set existingSecret=ot-secrets) ;;
        scale) ARGS=(--set existingSecret=ot-secrets -f "$CHART_REL/values-scale.yaml") ;;
        ci-cpu) ARGS=(-f "$CHART_REL/ci/cpu-values.yaml") ;;
        ci-gpu) ARGS=(-f "$CHART_REL/ci/gpu-values.yaml") ;;
    esac
}

lint_all() {
    local set rc=0
    for set in "${VALUE_SETS[@]}"; do
        set_args "$set"
        in_image "$CT_IMAGE" helm lint --strict --kube-version "$KUBE_VERSION" "$CHART_REL" "${ARGS[@]}" >&2 || rc=1
    done
    return "$rc"
}

kubeconform_all() {
    local set rc=0
    for set in "${VALUE_SETS[@]}"; do
        set_args "$set"
        in_image "$CT_IMAGE" helm template ot "$CHART_REL" --kube-version "$KUBE_VERSION" "${ARGS[@]}" >"$WORK/$set.yaml" || {
            rc=1
            continue
        }
        in_image "$KUBECONFORM_IMAGE" -strict -summary -kubernetes-version "$KUBE_VERSION" \
            "/work/$set.yaml" >&2 || rc=1
    done
    return "$rc"
}

# Each ci/ file renders as is (the control), and the same file plus one unknown key is refused by the
# schema: a refusal for any other reason (a kubeVersion mismatch, a template error) is not a pass.
schema_rejects() {
    local file out rc=0
    for file in cpu gpu; do
        in_image "$CT_IMAGE" helm template ot "$CHART_REL" --kube-version "$KUBE_VERSION" \
            -f "$CHART_REL/ci/$file-values.yaml" >/dev/null || {
                echo "   ci/$file-values.yaml does not render (control)" >&2
                rc=1
                continue
            }
        if out="$(in_image "$CT_IMAGE" helm template ot "$CHART_REL" --kube-version "$KUBE_VERSION" \
            -f "$CHART_REL/ci/$file-values.yaml" --set notAValueOfThisChart=1 2>&1)"; then
            echo "   values.schema.json accepted an unknown key with ci/$file-values.yaml" >&2
            rc=1
        elif ! grep -q "notAValueOfThisChart" <<<"$out"; then
            echo "   ci/$file-values.yaml plus an unknown key failed for another reason: $out" >&2
            rc=1
        fi
    done
    return "$rc"
}

ct_lint() {
    in_image "$CT_IMAGE" ct lint --charts "$CHART_REL" --validate-maintainers=false \
        "${CT_VERSION_FLAGS[@]}" >&2
}

trivy_config() {
    [[ -s "$WORK/default.yaml" ]] || {
        echo "   nothing rendered to scan" >&2
        return 1
    }
    in_image "$TRIVY_IMAGE" config --quiet --severity HIGH,CRITICAL --exit-code 1 \
        --ignore-policy /repo/deploy/helm/tests/trivy-ignore.rego \
        --cache-dir /work/trivy-cache /work/default.yaml >&2
}

parity() {
    [[ -s "$WORK/default.yaml" ]] || return 1
    FLOWER_PASSWORD=parity-check timeout 120 docker compose --project-directory "$REPO_ROOT" \
        -f "$REPO_ROOT/docker-compose.yml" -f "$REPO_ROOT/deploy/compose/docker-compose.prod.yml" \
        config --format json >"$WORK/compose.json" 2>/dev/null || return 1
    "$PYTHON" -I "$TESTS_DIR/check_parity.py" --rendered "$WORK/default.yaml" \
        --compose "$WORK/compose.json" --version "$(tr -d '[:space:]' <"$REPO_ROOT/VERSION")" \
        --minio-init "$REPO_ROOT/$CHART_REL/files/minio-init.sh" \
        --link-models "$REPO_ROOT/$CHART_REL/files/link-shared-models.sh" \
        --engine-overlay "$REPO_ROOT/scripts/lib/engine-overlay.sh" >&2
}

run_check "helm lint --strict (Helm $CT_HELM_MAJOR, every values set)" lint_all
run_check "helm template | kubeconform -strict (Kubernetes $KUBE_VERSION)" kubeconform_all
run_check "values.schema.json rejects an unknown key in each ci/ file" schema_rejects
run_check "ct lint" ct_lint
run_check "trivy config (HIGH, CRITICAL)" trivy_config
run_check "compose parity" parity

if ((${#failures[@]})); then
    echo "static: ${#failures[@]} check(s) failed: ${failures[*]}" >&2
    exit 1
fi
echo "static: every check passed" >&2
