# 14 Kubernetes: a basic Helm chart

- Status: planned
- Requirements: R6, R8, R14 ([list](00-requirements.md))
- Depends on: 04, 05, 07, 11
- Work items: K8S-1, K8S-2, K8S-3, K8S-4

Tracked in this file only. Decisions: [D10, D1](00-structural-decisions.md). Contract:
[C18, C12](README.md#upgrade-and-compatibility).

Sources: the Helm chart best-practices guide (<https://helm.sh/docs/chart_best_practices/>: conventions,
values, templates, labels, pods, RBAC); Helm hooks (<https://helm.sh/docs/topics/charts_hooks/>);
schema files (<https://helm.sh/docs/topics/charts/#schema-files>); chart tests
(<https://helm.sh/docs/topics/chart_tests/>); chart-testing (<https://github.com/helm/chart-testing>);
kubeconform (<https://github.com/yannh/kubeconform>); helm-docs (<https://github.com/norwoodj/helm-docs>);
the Kubernetes recommended labels
(<https://kubernetes.io/docs/concepts/overview/working-with-objects/common-labels/>) and Pod
Security Standards (<https://kubernetes.io/docs/concepts/security/pod-security-standards/>); the
k3d CUDA guide (<https://k3d.io/stable/usage/advanced/cuda/>); the NVIDIA device plugin
(<https://github.com/NVIDIA/k8s-device-plugin>); Trivy misconfiguration scanning
(<https://trivy.dev/latest/docs/scanner/misconfiguration/>); Semantic Versioning for the chart
version (<https://semver.org/>).

**Paths.** Paths are written as they are at commit 874949b7d. Every work item here runs in
phase 4, after the phase-2 moves, so it first resolves each existing path through the move ledger
(`inventory/move-map*.tsv`, `old path` to `new path`). New unit tests go in
`backend/tests/unit/tooling/` (L4).

## Goal

An advanced user can deploy OpenTranscribe on any Kubernetes cluster from one vendor-neutral
chart. The chart is proven to work, CPU and GPU, before it ships. Cloud-provider-specific
deployment is out of scope for this repository.

## Scope

- **In:** one chart at `deploy/helm/opentranscribe/`; generic Kubernetes resources; values for
  storage class, ingress, secrets and GPU; a test leg; one docs page.
- **Out:** resources of any one cloud, an operator, autoscaling on queue length, a chart
  repository. Each can follow once the basic chart is proven.

## Measured

- The source of truth for workloads is the `standard` compose chain: `docker-compose.yml` plus
  the production overlay. It has 21 services (plan 05). There is no compose "scale" chain: the
  chart's `values-scale.yaml` is the `scale` footprint.
- Volumes that more than one service of the base file mounts: `pipeline_scratch` (the API, four
  workers and the engine), `app_data` and `audit_fallback_logs` (the API and the CPU worker),
  the model caches (the API, three workers, the engine), the search synonyms directory (the
  search service and the API), and `engine_archive_credentials` (bucket set-up writes it, the
  engine reads it). On one node any volume can be shared; on several nodes a shared volume
  needs `ReadWriteMany` storage.
- Secrets that compose mounts as files: `ot_engine_internal_secret` and `ot_live_token_key`,
  both created by the manager. `.env` carries the rest.
- Readiness and liveness exist: `/health/ready` and `/health/live` on the API. The production
  API does not migrate on start; `/health/ready` answers 503 until the schema is at head.
- On the test host `helm` (4.3.0), `kubectl`, `k3d` (v5.9.0) and `trivy` are installed;
  `kind`, `kubeconform` and `ct` are not (they run from pinned images).
- `scripts/test-matrix.sh` holds its legs in one table and fails when a leg and its doc row
  disagree. Its stage 3 is `scripts/release/65-rehearse.sh`, the same script the release runs,
  so a scenario added there is run by both, once.
- Version sources are written by `scripts/release/20-bump.sh` and checked by
  `scripts/release/check-version-consistency.py`. Neither knows a chart.

## Design

| Topic | Choice |
|---|---|
| Workloads | From the `standard` compose chain: a Deployment per stateless service and per worker (the queue map of plan 07); beat and the engine as one replica with the `Recreate` strategy; the scaled GPU worker of compose is not mapped (replicas do that job here) |
| Migration and bucket set-up | K8S-1 decides, under two constraints written below. The default is an init container, not a hook |
| Data services | In-chart StatefulSets with the images compose pins; each has `enabled` and an external-endpoint alternative |
| Storage | `storageClass` and size per volume. A volume shared across workloads takes `sharedStorage.storageClass`, which must offer `ReadWriteMany` on a cluster of more than one node |
| Ingress | Optional; class name, hosts and TLS secret as values; no controller-specific annotations by default |
| Secrets | `existingSecret` by name is the documented path, with a documented key list, some keys mounted as files; a generated Secret only for a test install |
| GPU | The engine Deployment requests the device plugin's resource in `resources.limits`; the resource name and `runtimeClassName` are values; the engine keeps PCI bus device order. With no GPU request the engine runs its CPU profile, as the base compose file does |
| Footprints | `values.yaml` is `standard`; `values-scale.yaml` raises replicas; `ci/cpu-values.yaml` and `ci/gpu-values.yaml` are the test installs |
| Values | Chart structure in camelCase, as the Helm guide asks (`ingress.className`, `gpu.resourceName`). Application settings keep their D5 names: an `env:` map passes them unchanged into the ConfigMap and the Secret |
| Images | Fixed tags equal to `VERSION`; never a floating tag; third-party images by the digest compose pins |
| Labels | The standard `app.kubernetes.io/*` set; every pod template has a selector |
| Pod security | Every pod runs as the image's non-root user, with `allowPrivilegeEscalation: false`, no service-account token mounted, and resource requests on every container. The one stated exception is the opt-in init container that raises `vm.max_map_count` |

**Two constraints on how migration runs.** A `pre-install` hook runs before the chart's own
database exists, so it cannot migrate an in-chart database. A `post-install` hook runs after
`helm install --wait` has seen every workload ready, and the API is not ready until the schema
is at head, so that pair never finishes. The choice must work with the in-chart database and
with `--wait` (which `ct install` uses).

**Bounded deep-dive (K8S-1), with what decides each choice:**

| Question | Read or measure | Decides |
|---|---|---|
| How migration and bucket set-up run | The Helm hooks page; how `migrate` takes its lock and what it exits with (`backend/app/startup/migrate.py`) | An init container on the API with workers waiting for the schema, or another shape that meets both constraints |
| Shared volumes | Every volume more than one compose service mounts, and what is written to it | Per volume: a shared claim, or no volume because the object store already carries the data |
| Shared model cache | Whether engine and workers need the same volume at once | A shared claim, or an init step per pod |
| Secret keys | Every compose secret, every key the manager generates, every credential in the basic settings tier | The key list of `existingSecret`, and which keys are files |
| CPU install | The engine's CPU profile and its smallest model: time for one short file on the CI runner size | The file and the wait bound used by the smoke |
| k3d GPU image | The k3d CUDA guide; the CUDA base matching the engine image | The pinned Dockerfile for the test's k3s image |
| Search service on k3d | Whether the node's `vm.max_map_count` meets the search service's minimum, and how the chart can raise it | A documented node prerequisite, plus an opt-in privileged init container |
| CI runner limits | Memory of the CI runner against the CPU install's footprint | Whether the CPU install runs in CI or only in the full test run |
| Tool versions | The current releases of Helm, k3d, kubectl, kubeconform, chart-testing, helm-docs and the device plugin | One pinned version each, with image digests or binary checksums |

## Test leg

Scripts live beside the chart, in `deploy/helm/tests/`, and follow the test-harness rules: every
wait is bounded and uses a readiness signal, never a sleep; a trap removes everything the test
created on every exit; the cluster carries a unique name and a label, and only that cluster is
ever removed; no process is killed and no other project's container is touched.

| Step | What it proves | Runs in |
|---|---|---|
| 1 Static | `helm lint --strict`; `helm template` for each values file into kubeconform; `values.schema.json` rejects a bad value; `ct lint`; `trivy config` with no high or critical finding; the compose parity check | Pre-commit on chart changes; CI; test-matrix leg 1.11 (legs 1.9 and 1.10 are REL-1's, plan 15) |
| 2 CPU install | A throwaway k3d cluster; install with `--wait`; upload one short file from the licensed public test corpus through the API; it reaches completed with segments and speakers; search finds it; `helm test`; `helm uninstall` with the `ci/` values (`persistence.keepOnUninstall: false`) leaves no resource and no volume; with the defaults the data claims are kept on purpose | Scenario H of the rehearsal; once in development; CI if K8S-1 says the runner allows |
| 3 GPU install | k3d with the NVIDIA runtime image and the device plugin; the same smoke; the engine's health endpoint reports a GPU device and a lease during the job; `nvidia-smi` for the reserved GPU shows the engine process while the job runs | Scenario H of the rehearsal |

**Tools.** Step 1 runs its tools from two pinned images (chart-testing, which carries Helm, and
kubeconform), the way the `hadolint` hook runs its tool, so nothing is installed on a host and
CI and a developer run the same versions. Steps 2 and 3 need `k3d`, `kubectl` and `helm` on the
host at the pinned versions; the scripts check the versions first and stop with exit 3 and the
install line when one is missing. No script installs a tool.

**Closed (K8S-1 F2): `k3d` v5.9.0 is installed on the test host.** No work item installs it.
Step 1 (lint, template, kubeconform, schema) gates the chart; the two installs are recorded as
not measured, never as a pass, until they have run once, and R8 is not proven before then.

**GPU selection is by UUID, and it is asserted.**

- The script takes the GPU's UUID from one variable and creates the cluster with
  `--gpus '"device=<UUID>"'`. It never passes a count, `all` or an index: an index follows PCI
  order, CUDA's default order can differ, and a count exposes the first device.
- Before installing, it checks with `nvidia-smi --query-gpu=uuid` inside the cluster node that
  exactly one GPU is visible and that it is the given UUID. It refuses to continue otherwise.
- It refuses to start when that GPU already has a process on it.
- The engine pod keeps PCI bus device order (`CUDA_DEVICE_ORDER=PCI_BUS_ID`).
- The GPU is reserved for the run before the script starts.

**No fixed host port.** The smoke reaches the API through `kubectl port-forward` on a free port,
so it never competes with a running stack. **No model download.** The cluster mounts the host's
engine model cache read-only; a cold download is another scenario's job.

Step 3 is required for a release that ships the chart. Steps 2 and 3 are one scenario of
`scripts/release/65-rehearse.sh`, so the release and stage 3 of the test matrix both run them,
once. They get no leg of their own in the matrix: that would run them twice.

## Work items

Phase 4, after plan 05 (FP-2) and plan 07 (JOB-3). Order: K8S-1, then K8S-2, then K8S-3, then
K8S-4. K8S-2 also waits for CTR-3 (the chart copies the image references compose pins, and
CTR-3 is where they get their digests). K8S-3 also waits for CTR-3 (its Dockerfile must meet
the image rules) and for FP-5 (both edit the rehearsal script and its criteria).

| Shared file | Owner in phase 4, in this order |
|---|---|
| `scripts/release/65-rehearse.sh`, the `rehearse` block of `scripts/release/release-criteria.yaml`, the scenario list in `scripts/release/CLAUDE.md` | FP-5, then K8S-3 |
| `scripts/test-matrix.sh` and `docs-site/docs/developer-guide/full-test-matrix.md` | K8S-3 only |
| `scripts/release/20-bump.sh`, `scripts/release/check-version-consistency.py` | K8S-2 only |
| `.github/dependabot.yml` | K8S-3 (one entry) |
| The hook config and `docs-site/sidebars.ts` | The coordinator adds the handed-in lines at each merge |

### K8S-1 Design (R8)

- **Owns:** `docs/design/repo-hardening/inventory/kubernetes.md`. Read-only otherwise.
- **Steps:**
  1. Read the Helm best-practices guide (conventions, values, templates, labels, pods, RBAC),
     the hooks, schema and chart-test pages, the chart-testing docs and the k3d CUDA guide.
     Cite each.
  2. Map every service of the `standard` compose chain to a workload kind, with its command,
     ports, probes (the compose health check, as an exec or HTTP probe), mounts, environment
     and the user it runs as. A service with no workload gets a written reason.
  3. Write the values tree, one documented line per value, and the key list of
     `existingSecret`.
  4. Write the template file list K8S-2 creates, one line per file.
  5. Answer the nine questions above. The two that need a run (the CPU install time, the
     search service on k3d) get a script the coordinator runs once.
- **Checks and guard:** n/a, read-only. The phase-4 review verifies it (XL-3 ran in phase 1).
- **Done:** K8S-2 can write templates with no open choice: every service has a row, every
  value a line, every question an answer.

### K8S-2 The chart (R8)

- **Owns:** `deploy/helm/opentranscribe/**` except its `README.md`; in
  `scripts/release/20-bump.sh` one step that writes the chart's `appVersion`; in
  `scripts/release/check-version-consistency.py` one check (`chart-app-version`); new
  `backend/tests/unit/tooling/test_chart_version.py`. It hands the coordinator the wider
  `files:` pattern of the `version-consistency` hook.
- **Steps:**
  1. `Chart.yaml`: `apiVersion: v2`, `version: 0.1.0`, `appVersion` equal to `VERSION`,
     `kubeVersion`. A `CHANGELOG.md` for the chart (C18). A `.helmignore`.
  2. `values.yaml` with every value documented in the comment form helm-docs reads;
     `values-scale.yaml`; `values.schema.json` (required keys, enums, no unknown top-level
     key); `ci/cpu-values.yaml` and `ci/gpu-values.yaml`.
  3. Templates per K8S-1's file list. One helper file holds names and the label set. The
     workers come from one template that ranges over a `workers` map, not seven copies.
     `NOTES.txt`. A `helm test` pod that calls `/health/ready`.
  4. The version step and check, with a test that a chart `appVersion` differing from
     `VERSION` fails the check. Watch it fail first.
- **Checks:** step 1 of the test leg through `deploy/helm/tests/static.sh` if K8S-3's script
  exists; until then the same commands from the pinned chart-testing image, by hand. No
  cluster is needed.
- **Guard:** the static leg (wired by K8S-3); the `chart-app-version` check.
- **Done:** step 1 is green for every values file; a bad value in each `ci/` file is rejected
  by the schema; the release bump keeps the chart in step.
- **Stop and report if:** a template needs a value K8S-1's tree does not have.

### K8S-3 Test leg, matrix leg, scenario, CI (R8)

- **Owns:** `deploy/helm/tests/**`: `static.sh`, `install-cpu.sh`, `install-gpu.sh`, `lib/`,
  `tool-versions.env`, `check_parity.py`, and `k3s-gpu/Dockerfile` with its ignore file; leg
  1.11 in `scripts/test-matrix.sh` and its row in
  `docs-site/docs/developer-guide/full-test-matrix.md`; Scenario H in
  `scripts/release/65-rehearse.sh` with its criteria in `scripts/release/release-criteria.yaml`
  and its line in `scripts/release/CLAUDE.md`; new `.github/workflows/helm.yml`; one
  `.github/dependabot.yml` entry for the k3s image directory; new
  `backend/tests/unit/tooling/test_helm_scripts.py` and `test_helm_compose_parity.py`. It hands
  the coordinator the hook stanza `helm-static`.
- **Steps:**
  1. `tool-versions.env`: K8S-1's pins, images by digest. `static.sh` runs step 1 from them
     and fails closed when Docker is missing. `ct lint` runs without the version-increment
     check in the hook and the script; the workflow runs it with the check on pull requests.
  2. `check_parity.py` reads the rendered chart and the resolved compose model: every service
     of the `standard` chain has a workload or a reasoned exemption; third-party image
     references are equal; first-party repositories are equal and the tag is `VERSION`. Its
     pytest runs it on fixtures, with no Helm on the path.
  3. The two install scripts, to the harness rules above. They reuse
     `scripts/release-tests/lib/api-client.sh`, `assertions.sh` and `model-cache.sh` and the
     media from `scripts/release-tests/provision-test-media.sh`. They take the images to load
     as arguments (`k3d image import`), never pull a first-party tag, and need `--yes`.
  4. The GPU script: the UUID variable and the three refusals above, each a function with a
     unit test on stubbed `nvidia-smi`, `k3d` and `docker`.
  5. `k3s-gpu/Dockerfile` from the k3d CUDA guide, bases pinned by digest; the image tag
     carries a hash of its build context, the way the test identity-provider image does.
  6. Leg 1.11 and its doc row in one commit. Scenario H after the existing scenarios, with the
     criteria `helm-cpu-install` and `helm-gpu-install`, declared and recorded in one commit.
     A release that ships the chart and has no green GPU criterion fails the stage.
  7. The workflow: the static step always; the CPU install if K8S-1 said the runner allows.
     Actions pinned by commit; least permissions.
- **Checks:** `shellcheck`; `shfmt`; the unit tests with stubbed `helm`, `k3d`, `kubectl`,
  `docker` and `nvidia-smi`, among them: a failed install still deletes its cluster; a second
  GPU or another UUID is refused; a busy GPU is refused; the cluster name is never a
  wildcard. `scripts/test-matrix.sh --list` (the leg and the doc agree). Steps 2 and 3 are
  pending the full test run.
- **Guard:** the static leg; the parity check; the two rehearsal criteria.
- **Done:** step 2 is green once in development, run by the coordinator on a throwaway
  cluster; steps 2 and 3 are green in the release round, with the GPU UUID assertion and the
  GPU proof in the report.
- **Stop and report if:** the smoke needs a change inside `scripts/release-tests/lib/` (FP-5
  owns it in this phase).

### K8S-4 Docs (R6, R8)

- **Owns:** new `docs-site/docs/operations/kubernetes.md`; `deploy/helm/opentranscribe/README.md`
  (generated). It hands the coordinator the sidebar line and the hook stanza
  `helm-docs-current`.
- **Steps:** generate the chart README, with the full values table, by helm-docs from the
  comments in `values.yaml`; never write the table by hand. Write one page to the density
  standard of plan 13: prerequisites (among them shared storage on more than one node and the
  search service's kernel setting), install in three commands, the values that matter (storage
  class, ingress, secret keys, GPU), upgrade and uninstall, what was tested (single-node k3d,
  CPU and GPU) and what was not (multi-node GPU scheduling, any cloud provider's managed
  Kubernetes). The page says the chart is experimental (`0.x`).
- **Checks:** the docs build; `guard-doc-references`; the helm-docs `--check` run (regenerate
  and compare).
- **Guard:** `guard-docs-pages`; hook `helm-docs-current`.
- **Done:** a reader with a cluster can install from the page alone; every command on the page
  is one the test leg runs.

## Depends on

Plan 05 (footprints), plan 07 (queue map), plan 04 (settings tiers), plan 11 (images and the
digest pins the chart copies).
