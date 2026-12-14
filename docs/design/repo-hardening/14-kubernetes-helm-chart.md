# 14 Kubernetes: a basic Helm chart

- Status: planned
- Requirements: R8 ([list](00-requirements.md))
- Depends on: 04, 05, 07, 11
- Lanes: K8S-1, K8S-2, K8S-3, K8S-4

Tracked in this file only. Decisions: [D10, D1](00-structural-decisions.md). Contract:
[C18, C12](README.md#upgrade-and-compatibility).

## Goal

An advanced user can deploy OpenTranscribe on any Kubernetes cluster from one vendor-neutral
chart. The chart is proven to work, CPU and GPU, before it ships. The managed cloud deployment is
separate work in another repo; nothing cloud-specific belongs here.

## Scope

- **In:** one chart at `deploy/helm/opentranscribe/`; generic Kubernetes resources; values for
  storage class, ingress, secrets and GPU; a test leg; one docs page.
- **Out:** resources of any one cloud, an operator, autoscaling on queue length, a chart
  repository. Each can follow once the basic chart is proven.

## Design

| Topic | Choice |
|---|---|
| Workloads | From the compose `scale` layout: a Deployment per stateless service and per worker kind (from the queue map of plan 07); beat as one replica; `migrate` and bucket set-up as hook Jobs |
| Data services | In-chart StatefulSets with the images compose pins; each has `enabled` and an external-endpoint alternative |
| Storage | `storageClass` and size per volume; the model cache as one shared volume |
| Ingress | Optional; class name, hosts and TLS secret as values; no controller-specific annotations by default |
| Secrets | `existingSecret` by name is the documented path; a generated Secret only for a test install |
| GPU | The engine Deployment requests the device plugin's resource in `resources.limits`; the resource name and `runtimeClassName` are values; the engine keeps PCI bus device order |
| Footprints | `values.yaml` is `standard`; `values-scale.yaml` raises replicas; `ci/cpu-values.yaml` and `ci/gpu-values.yaml` are the test installs |
| Settings | The same names as D5's basic and advanced tiers, through a ConfigMap and the Secret. No second vocabulary |
| Images | Fixed tags equal to `VERSION`; never a floating tag |
| Labels | The standard `app.kubernetes.io/*` set; every pod template has a selector |

**Bounded deep-dive (K8S-1), with what decides each choice:**

| Question | Read or measure | Decides |
|---|---|---|
| CPU install model | The engine's CPU profile and its smallest model: time for one short file on the CI runner size | The file and the wait bound used by the smoke |
| Shared model cache | Whether engine and workers need the same volume at once | `ReadWriteMany`, or an init step per pod |
| Job hooks | The Helm docs on hooks and their delete policies | How `migrate` runs on install and on upgrade |
| k3d GPU image | The k3d CUDA guide; the CUDA base matching the engine image | The pinned Dockerfile for the test's k3s image |
| CI runner limits | Memory of the CI runner against the CPU install's footprint | Whether the CPU install runs in CI or only in the wave |

## Test leg

Scripts live with the chart, in `deploy/helm/tests/`, and follow the harness rules: every wait is
bounded and uses a readiness signal, never a sleep; a trap removes everything the test created on
every exit; the cluster and its containers carry a label and only labelled resources are ever
removed; no process is killed.

| Step | What it proves | Runs in |
|---|---|---|
| 1 Static | `helm lint --strict`; `helm template` for each values file into kubeconform; `values.schema.json` rejects a bad value; `ct lint` | Pre-commit on chart changes; CI |
| 2 CPU install | A throwaway k3d (or kind) cluster; install; readiness by probes; upload one short file from the licensed public test corpus through the API; it reaches completed with segments and speakers; search finds it; `helm uninstall` leaves no resource and no volume | CI where the runner allows (K8S-1 decides); every wave that touches the chart; the release test matrix |
| 3 GPU install | k3d with the NVIDIA runtime image and the device plugin; the same smoke; the engine's health endpoint reports a GPU device and a lease during the job; `nvidia-smi` on the reserved GPU shows the engine process while the job runs | The wave and the release test matrix only |

- Step 3 is required for a release that ships the chart. It uses one GPU. Before it starts, the
  coordinator reserves that GPU through the shared-host protocol and confirms it is idle; the
  script refuses to start on a GPU that is in use.
- Steps 2 and 3 are a stage of `scripts/test-matrix.sh` and a scenario of the release rehearsal.
  They are not a separate harness.

## Lanes

Phase 4, after plan 05 (FP-2) and plan 07 (JOB-4). Order: K8S-1 → K8S-2 → K8S-3 → K8S-4.

### K8S-1 Design (Opus, high, read-only; R8)

- **Owns:** `inventory/kubernetes.md`.
- **Steps:** read the Helm best-practices guide (conventions, values, templates, labels, pods,
  RBAC), the Helm hooks page, the chart-testing docs and the k3d CUDA guide, and cite each; map
  every service of the compose `scale` layout to a workload kind; write the values tree with one
  documented line per value; answer the five questions above.
- **Done:** K8S-2 can write templates with no open choice.

### K8S-2 The chart (Sonnet, medium; R8)

- **Owns:** `deploy/helm/opentranscribe/**`.
- **Steps:** `Chart.yaml` (version `0.1.0`, `appVersion` from `VERSION`); `values.yaml` with
  every value documented; `values.schema.json`; templates per K8S-1's map; `NOTES.txt`; a
  `helm test` pod that calls the health endpoint; the two `ci/` values files.
- **Checks:** step 1 of the test leg, run locally (no cluster needed).
- **Guard:** hook `helm-static` on `deploy/helm/**`; `version-consistency` covers `appVersion`.
- **Done:** step 1 is green for every values file.

### K8S-3 Test leg, matrix stage, CI (Sonnet, medium; R8)

- **Owns:** `deploy/helm/tests/**`, the pinned k3s GPU image file, a new stage in
  `scripts/test-matrix.sh`, a new scenario entry in the release rehearsal, a new workflow file,
  `backend/tests/unit/test_helm_compose_parity.py`.
- **Steps:**
  1. Write the CPU install script and the GPU install script to the harness rules above. Reuse
     the release tests' API client and assertion libraries for the smoke.
  2. Load locally built images into the cluster; never pull a floating tag.
  3. Add the stage to the test matrix and the scenario to the rehearsal.
  4. Add the workflow: static checks always; the CPU install if K8S-1 said the runner allows.
     Actions pinned by commit.
  5. Write the parity test: every service of the compose `scale` layout has a workload; images
     and tags are equal.
- **Checks:** `shellcheck`; unit tests with stubbed `helm`, `k3d` and `kubectl`; a self-test that
  a failed install still tears everything down. Steps 2 and 3 are pending the wave.
- **Guard:** the parity test; the matrix stage; a release that ships the chart without a green
  GPU row fails the rehearsal's criteria.
- **Done:** steps 2 and 3 are green in a wave, with the GPU proof in the report.

### K8S-4 Docs (Sonnet, medium; R6, R8)

- **Owns:** `docs-site/docs/operations/kubernetes.md`, the chart `README.md`.
- **Steps:** one page to the density standard of plan 13: prerequisites, install in three
  commands, the values that matter (storage class, ingress, secret, GPU), upgrade and uninstall,
  what was tested (single-node k3d, CPU and GPU) and what was not (multi-node GPU scheduling,
  any managed cloud).
- **Guard:** `guard-docs-pages`; the values table is generated from `values.yaml`.
- **Done:** a reader with a cluster can install from the page alone.

## Depends on

Plan 05 (footprints), plan 07 (queue map), plan 04 (settings tiers), plan 11 (images).
