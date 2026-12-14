# 14 Kubernetes: a basic Helm chart

- Status: planned
- Requirements: R6, R8, R14 ([list](00-requirements.md))
- Depends on: 04, 05, 07, 11
- Work items: K8S-1, K8S-2, K8S-3, K8S-4

Tracked in this file only. Decisions: [D10, D1](00-structural-decisions.md). Contract:
[C18, C12](README.md#upgrade-and-compatibility).

Sources: the Helm chart best-practices guide (<https://helm.sh/docs/chart_best_practices/>: conventions,
values, templates, labels, pods, RBAC); Helm hooks (<https://helm.sh/docs/topics/charts_hooks/>);
chart-testing (<https://github.com/helm/chart-testing>); kubeconform
(<https://github.com/yannh/kubeconform>); the k3d CUDA guide
(<https://k3d.io/stable/usage/advanced/cuda/>); Semantic Versioning for the chart version
(<https://semver.org/>).

## Goal

An advanced user can deploy OpenTranscribe on any Kubernetes cluster from one vendor-neutral
chart. The chart is proven to work, CPU and GPU, before it ships. Cloud-provider-specific
deployment is out of scope for this repository.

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
| Values | Chart structure in camelCase, as the Helm guide asks (`ingress.className`, `gpu.resourceName`). Application settings keep their D5 names: an `env:` map passes them unchanged into the ConfigMap and the Secret |
| Images | Fixed tags equal to `VERSION`; never a floating tag |
| Labels | The standard `app.kubernetes.io/*` set; every pod template has a selector |

**Bounded deep-dive (K8S-1), with what decides each choice:**

| Question | Read or measure | Decides |
|---|---|---|
| CPU install model | The engine's CPU profile and its smallest model: time for one short file on the CI runner size | The file and the wait bound used by the smoke |
| Shared model cache | Whether engine and workers need the same volume at once | `ReadWriteMany`, or an init step per pod |
| Job hooks | The Helm docs on hooks and their delete policies | How `migrate` runs on install and on upgrade |
| k3d GPU image | The k3d CUDA guide; the CUDA base matching the engine image | The pinned Dockerfile for the test's k3s image |
| Search service on k3d | Whether the node's `vm.max_map_count` meets the search service's minimum, and how the chart can raise it | A documented node prerequisite, plus an opt-in privileged init container |
| CI runner limits | Memory of the CI runner against the CPU install's footprint | Whether the CPU install runs in CI or only in the full test run |

## Test leg

Scripts live with the chart, in `deploy/helm/tests/`, and follow the test-harness rules: every
wait is bounded and uses a readiness signal, never a sleep; a trap removes everything the test
created on every exit; the cluster and its containers carry a label and only labelled resources
are ever removed; no process is killed and no other project's container is touched.

| Step | What it proves | Runs in |
|---|---|---|
| 1 Static | `helm lint --strict`; `helm template` for each values file into kubeconform; `values.schema.json` rejects a bad value; `ct lint` | Pre-commit on chart changes; CI |
| 2 CPU install | A throwaway k3d (or kind) cluster; install; readiness by probes; upload one short file from the licensed public test corpus through the API; it reaches completed with segments and speakers; search finds it; `helm uninstall` leaves no resource and no volume | CI where the runner allows (K8S-1 decides); once during development on a throwaway stack; the release test matrix |
| 3 GPU install | k3d with the NVIDIA runtime image and the device plugin; the same smoke; the engine's health endpoint reports a GPU device and a lease during the job; `nvidia-smi` for the reserved GPU shows the engine process while the job runs | The release test matrix |

**GPU selection is by UUID, and it is asserted.**

- The script takes the GPU's UUID from one variable and creates the cluster with
  `--gpus '"device=<UUID>"'`. It never passes a count, `all` or an index: an index follows PCI
  order, CUDA's default order can differ, and a count exposes the first device.
- Before installing, it checks with `nvidia-smi --query-gpu=uuid` inside the cluster that exactly
  one GPU is visible and that it is the given UUID. It refuses to continue otherwise.
- It refuses to start when that GPU already has a process on it.
- The engine pod keeps PCI bus device order (`CUDA_DEVICE_ORDER=PCI_BUS_ID`).
- The GPU is reserved for the run before the script starts.

Step 3 is required for a release that ships the chart. Steps 2 and 3 are a stage of
`scripts/test-matrix.sh` and a scenario of the release rehearsal, not a separate harness, and the
rehearsal runs them once.

## Work items

Phase 4, after plan 05 (FP-2) and plan 07 (JOB-3). Order: K8S-1 → K8S-2 → K8S-3 → K8S-4.

### K8S-1 Design (R8)

- **Owns:** `inventory/kubernetes.md`.
- **Steps:** read the Helm best-practices guide (conventions, values, templates, labels, pods,
  RBAC), the Helm hooks page, the chart-testing docs and the k3d CUDA guide, and cite each; map
  every service of the compose `scale` layout to a workload kind; write the values tree with one
  documented line per value; answer the six questions above.
- **Checks and guard:** n/a, read-only; verified by XL-3.
- **Done:** K8S-2 can write templates with no open choice.

### K8S-2 The chart (R8)

- **Owns:** `deploy/helm/opentranscribe/**`.
- **Steps:** `Chart.yaml` (version `0.1.0`, `appVersion` from `VERSION`); `values.yaml` with
  every value documented; `values.schema.json`; templates per K8S-1's map; `NOTES.txt`; a
  `helm test` pod that calls the health endpoint; the two `ci/` values files.
- **Checks:** step 1 of the test leg, run locally (no cluster needed).
- **Guard:** hook `helm-static` on `deploy/helm/**`; `version-consistency` covers `appVersion`.
- **Done:** step 1 is green for every values file.

### K8S-3 Test leg, matrix stage, CI (R8)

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
  a failed install still tears everything down. Steps 2 and 3 are pending the full test run.
- **Guard:** the parity test; the matrix stage; a release that ships the chart without a green
  GPU row fails the rehearsal's criteria.
- **Done:** step 2 is green once in development; steps 2 and 3 are green in the release test
  matrix, with the GPU UUID assertion and the GPU proof in the report.

### K8S-4 Docs (R6, R8)

- **Owns:** `docs-site/docs/operations/kubernetes.md`, the chart `README.md`.
- **Steps:** one page to the density standard of plan 13: prerequisites, install in three
  commands, the values that matter (storage class, ingress, secret, GPU), upgrade and uninstall,
  what was tested (single-node k3d, CPU and GPU) and what was not (multi-node GPU scheduling,
  any cloud provider's managed Kubernetes).
- **Guard:** `guard-docs-pages`; the values table is generated from `values.yaml`.
- **Done:** a reader with a cluster can install from the page alone.

## Depends on

Plan 05 (footprints), plan 07 (queue map), plan 04 (settings tiers), plan 11 (images).
