---
title: Kubernetes
description: Install OpenTranscribe on a Kubernetes cluster with the experimental Helm chart, and what was and was not tested
---

The chart at `deploy/helm/opentranscribe/` runs the same services as the `standard` compose stack
(API, workers, engine, web server, Postgres, Redis, the object store, OpenSearch) on any Kubernetes cluster.

:::warning Experimental
The chart is version `0.x` and experimental: values and templates can change between `0.x`
versions (see its `CHANGELOG.md`). It has been tested **only on a single-node k3d cluster**, CPU
and GPU. Multi-node GPU scheduling and any cloud provider's managed Kubernetes are untested.
:::

## Prerequisites

- Kubernetes 1.32 or newer (`kubeVersion` in `Chart.yaml`) and Helm 3.
- **Shared storage.** Scratch, models, app-data and audit-logs are claims shared by several pods.
  On more than one node they need a StorageClass that supports `ReadWriteMany`
  (`sharedStorage.storageClass`). On a one-node cluster set `sharedStorage.accessMode=ReadWriteOnce`.
- **Search kernel setting.** OpenSearch needs `vm.max_map_count` of at least 262144 on the node.
  Set it on the node, or enable the privileged init container with `--set opensearch.sysctlInit.enabled=true`.
- For GPU: the NVIDIA device plugin on the node, and a RuntimeClass (`gpu.runtimeClassName`,
  usually `nvidia`) where the NVIDIA runtime is not the default.
- **k3d or kind on a machine with more than one GPU.** Their nodes are privileged containers, and a
  privileged container gets the device node of every GPU on the machine: `--gpus device=<UUID>` (or
  `--gpus=1`, as in the k3d CUDA guide) does not limit the node to that card, so the device plugin
  and any pod can be given any card. Remove the other cards' device nodes in the node before k3s
  starts, as the chart's test leg does (`deploy/helm/tests/k3s-gpu/isolate-gpu.sh`, the same step
  NVIDIA's `nvkind` runs for kind). This keeps ordinary workloads off the other cards; it is not a
  security boundary, because root in the node or a privileged pod can recreate the nodes. Use a
  real node (or a VM with only that GPU passed through) when the other cards must be protected.
- Model sets provisioned for the engine, as for compose (`./scripts/ops/download-models.sh`).
  A read-only claim holding the contents of the model cache's `engine/` directory is passed as
  `engine.models.sharedExistingClaim`. Before the engine starts, the `link-models` init container
  links every set of that claim into the writable models claim the engine serves from (no weight is
  copied). It stops the pod, naming the set, when one of `engine.models.requiredSets` is missing or
  no set is verified: `kubectl logs <engine pod> -c link-models` shows why.
- Install one release per namespace: Service names are fixed (`postgres`, `redis`, `minio`,
  `opensearch`, `backend`, `ot-engine`, `internal-rpc`, `frontend`, `flower`, `docs`).

## Install

The chart is not published to a chart repository; install from a checkout.

```bash
# 1. Namespace and the Secret holding every credential
kubectl create namespace opentranscribe
kubectl --namespace opentranscribe create secret generic ot-secrets \
  --from-literal=POSTGRES_USER=opentranscribe \
  --from-literal=POSTGRES_PASSWORD="$(openssl rand -hex 16)" \
  --from-literal=JWT_SECRET_KEY="$(openssl rand -hex 32)" \
  --from-literal=ot_engine_internal_secret="$(openssl rand -hex 32)"
  # ...and every other key of the table below

# 2. Install (CPU)
helm install ot deploy/helm/opentranscribe --namespace opentranscribe --set existingSecret=ot-secrets

# 3. Check
helm test ot --namespace opentranscribe
```

The Secret needs these keys; `deploy/helm/opentranscribe/README.md` explains each one.

| Key | How to make it |
|---|---|
| `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB` | your choice |
| `REDIS_PASSWORD`, `MINIO_ROOT_USER`, `MINIO_ROOT_PASSWORD` | random |
| `MINIO_KMS_SECRET_KEY` | `opentranscribe-key:` then `openssl rand -base64 32` |
| `OPENSEARCH_ADMIN_PASSWORD`, `OPENSEARCH_PASSWORD` | the same random value, strong enough for the search service |
| `JWT_SECRET_KEY` | `openssl rand -hex 32` |
| `ENCRYPTION_KEY` | random; losing it loses every stored credential |
| `FLOWER_PASSWORD` | `openssl rand -hex 16` |
| `INITIAL_ADMIN_PASSWORD` | your choice (the admin email goes in `env.INITIAL_ADMIN_EMAIL`) |
| `ot_engine_internal_secret` | 32 random bytes as hex (`openssl rand -hex 32`); mounted as a file |
| `ot_live_token_key` | optional Ed25519 key (`openssl genpkey -algorithm ed25519`); mounted as a file |

Without `ot_live_token_key`, live sessions answer 503. To enable them, also put the public key
as `<kid>.pub.pem` in a ConfigMap named in `liveKeys.existingConfigMap`.

Without an Ingress, reach the web server with
`kubectl --namespace opentranscribe port-forward svc/frontend 8080:8080` and open `http://localhost:8080`.

## The values that matter

Set them with `--set` or a file passed to `-f`. The full table is in the chart README.

| Value | Meaning |
|---|---|
| `existingSecret` | Secret above; required (or `testSecret.create=true` for a throwaway test install only) |
| `sharedStorage.storageClass`, `sharedStorage.accessMode` | class and access mode of the shared claims |
| `engine.persistence.storageClass`, `postgres.persistence.storageClass` (and `redis`, `minio`, `opensearch`, `flower`) | class of each single-writer claim |
| `ingress.enabled`, `ingress.className`, `ingress.hosts`, `ingress.tlsSecretName` | one Ingress to the web server; `hosts` maps a host name to a path |
| `gpu.enabled`, `gpu.runtimeClassName`, `gpu.nodeSelector` | the engine requests one `nvidia.com/gpu` and runs its GPU profile |
| `postgres.enabled=false` with `postgres.external.host` (same for `redis`, `minio`, `opensearch`) | use a service you already run |
| `env`, `secretEnv` | extra application settings; `secretEnv` maps a setting name to a key in the Secret |
| `image.tag` | image tag; empty means the chart's `appVersion` |
| `replicas`, `concurrency`, `resources` (each a map by worker or component) | sizing |

For the larger footprint, add `-f deploy/helm/opentranscribe/values-scale.yaml` after your own
values file; it needs `ReadWriteMany` storage.

GPU example:

```bash
helm install ot deploy/helm/opentranscribe --namespace opentranscribe \
  --set existingSecret=ot-secrets --set gpu.enabled=true --set gpu.runtimeClassName=nvidia
```

## Upgrade and uninstall

```bash
helm upgrade ot deploy/helm/opentranscribe --namespace opentranscribe --reuse-values
helm uninstall ot --namespace opentranscribe
```

`persistence.keepOnUninstall` defaults to `true`: uninstall keeps every claim (and so your data).
Delete the claims yourself to remove the data. Back up before an upgrade; see [Upgrading](./upgrading.md).

## What was tested

| Tested | Not tested |
|---|---|
| Single-node k3d, CPU, with `ci/cpu-values.yaml` (release rehearsal Scenario H, criterion `helm-cpu-install`) | Multi-node clusters and `ReadWriteMany` storage |
| Single-node k3d, GPU, with `ci/gpu-values.yaml` (release rehearsal Scenario H, criterion `helm-gpu-install`) | Multi-node GPU scheduling |
| `helm lint --strict` on every commit (the chart pre-commit hooks) | Any cloud provider's managed Kubernetes |

The two `ci/` files are test installs, not production values: they use `testSecret.create=true`,
small claims and `ReadWriteOnce`.

## Running the chart test legs

Each leg creates a throwaway single-node k3d cluster, installs the chart with a `ci/` values file,
uploads one clip, checks for transcript segments, a speaker and a search hit, runs `helm test`,
uninstalls, checks that nothing of the release is left, and deletes the cluster. The release
rehearsal runs both as Scenario H. By hand:

```bash
deploy/helm/tests/install-cpu.sh --yes IMAGE...
OT_HELM_GPU_UUID=GPU-... deploy/helm/tests/install-gpu.sh --yes IMAGE...
```

`IMAGE...` are the backend, engine and web server images the chart renders, built locally: they are
imported into the cluster, never pulled. Exit codes: 0 pass, 1 a step failed, 2 usage, 3 a
precondition is not met (the leg was not measured).

- **The first run needs the network.** Only the first-party images are imported. The node pulls the
  k3s image and `k3d-tools` (which `k3d image import` uses), and Postgres, Redis, OpenSearch and
  the object store from Docker Hub by digest. The GPU leg also builds its node image from the CUDA
  base image on nvcr.io, the NVIDIA container toolkit's apt repository and the `docker/dockerfile`
  frontend, and pulls the NVIDIA device plugin. Later runs reuse what Docker cached.
- **The GPU leg uses one card and asserts it.** The node image removes every other card's device
  node before k3s starts and refuses to start without `OT_HELM_GPU_UUID`. The leg then checks that
  `nvidia-smi` in the node lists only that UUID, that the node holds only its device node (again after
  the device plugin has started), that the plugin advertises one `nvidia.com/gpu`, and, before any
  job, that `nvidia-smi` in the engine pod lists only that UUID and that the pod's device cgroup lets
  it open only that card. Any other answer fails the leg.
- **The GPU leg needs an idle card.** `OT_HELM_GPU_UUID` names exactly one card, from
  `nvidia-smi --query-gpu=index,uuid --format=csv,noheader`. The leg refuses a card that any compute
  process holds (exit 3), so stop the development stack first (`./opentr.sh stop`): its engine
  holds a card, and the rehearsal requires the stack stopped anyway.
- **Models are not downloaded.** The cluster mounts the provisioned model cache read-only
  (`OT_HELM_MODEL_CACHE`, default the checkout's `models/`); its `engine/` directory is the
  `ot-models-ro` claim. The first GPU start compiles CUDA kernels and tunes speaker detection, so it
  is slower than later ones.
- A failed leg writes pod descriptions and logs under `OT_HELM_LOG_DIR` before it deletes the
  cluster.
