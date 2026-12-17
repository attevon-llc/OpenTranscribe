# Kubernetes chart design (K8S-1)

- Work item: K8S-1 of [plan 14](../14-kubernetes-helm-chart.md). Design only: no chart, no cluster,
  no script was created. Verified by the phase-4 review.
- Written 2026-12-17 on `hardening/phase-2` (4bfd587b0), **before** FP-2, JOB-3 and CTR-3 have
  merged. Three things are therefore re-checked by K8S-2 when it starts, and nothing else:
  1. the queue list of each worker (section 2) against JOB-3's queue map;
  2. the image lines (section 4, `image.*`): K8S-2 copies the digests CTR-3 pins. This note names
     images and never a digest;
  3. file paths, through the move ledger.
- Host facts used (read-only): `k3d` v5.9.0 with k3s v1.35.5-k3s1 as its default node image
  (`k3d version`); Helm v4.3.0; kubectl client v1.37.3; trivy 0.76.2; Docker 29.10.1 with the
  NVIDIA container toolkit 1.20.2; `vm.max_map_count` = 1048576; `k3d cluster list` is empty.

## 1. Documents read

| Page | What this note takes from it |
|---|---|
| Helm, values <https://helm.sh/docs/chart_best_practices/values/> | camelCase names that begin with a lowercase letter; "flat should be favored over nested"; "quote all strings"; maps, not lists, so `--set` works; each comment "should begin with the name of the property that it describes" |
| Helm, templates <https://helm.sh/docs/chart_best_practices/templates/> | "Each resource definition should be in its own template file"; dashed file names that "reflect the resource kind"; "all defined template names should be namespaced" |
| Helm, pods <https://helm.sh/docs/chart_best_practices/pods/> | "A container image should use a fixed tag or the SHA of the image"; "All PodTemplate sections should specify a selector" |
| Helm, RBAC <https://helm.sh/docs/chart_best_practices/rbac/> | `serviceAccount.create`, `serviceAccount.name`, the `serviceAccountName` helper. The chart creates no Role, so there is no `rbac.create` |
| Helm, labels <https://helm.sh/docs/chart_best_practices/labels/> and Kubernetes recommended labels <https://kubernetes.io/docs/concepts/overview/working-with-objects/common-labels/> | The `app.kubernetes.io/*` set (cited by plan 14; not re-read in this lane) |
| Helm hooks <https://helm.sh/docs/topics/charts_hooks/> | pre-install runs "before any resources are created"; post-install "after all resources are loaded"; a Job hook blocks until it "successfully runs to completion"; hook resources are "not tracked or managed as part of the release" |
| Helm chart tests <https://helm.sh/docs/topics/chart_tests/> | `helm.sh/hook: test`; tests live under `templates/tests/`; "The container should exit successfully (exit 0)" |
| Helm install, v4.3 <https://helm.sh/docs/helm/helm_install/> | `--wait` alone selects the `watcher` strategy; the default when omitted is `hookOnly`; `--timeout` default 5m0s; `--rollback-on-failure` |
| chart-testing <https://github.com/helm/chart-testing> (release v3.15.0) | `ct lint`, `ct install` once per `ci/*-values.yaml`; its changelog bumps the Helm **v3** library |
| Kubernetes init containers <https://kubernetes.io/docs/concepts/workloads/pods/init-containers/> | "Each init container must complete successfully before the next one starts"; on failure "the kubelet repeatedly restarts that init container until it succeeds"; no probes on a regular init container |
| Kubernetes GPUs <https://kubernetes.io/docs/tasks/manage-gpus/scheduling-gpus/> | "GPUs are only supposed to be specified in the `limits` section" |
| Pod Security Standards <https://kubernetes.io/docs/concepts/security/pod-security-standards/> | Baseline forbids `privileged` and `spec.volumes[*].hostPath`; its allowed added capabilities include `CHOWN`, `DAC_OVERRIDE`, `FOWNER` |
| k3d CUDA guide <https://k3d.io/stable/usage/advanced/cuda/> and its Dockerfile <https://github.com/k3d-io/k3d/blob/main/docs/usage/advanced/cuda/Dockerfile> | Section 8 |
| k3d `cluster create` <https://k3d.io/stable/usage/commands/k3d_cluster_create/>, `image import` <https://k3d.io/stable/usage/commands/k3d_image_import/>, and `--help` of the installed v5.9.0 | Section 8 |
| NVIDIA device plugin <https://github.com/NVIDIA/k8s-device-plugin> | README names v0.17.1; resource `nvidia.com/gpu`; a RuntimeClass `nvidia` when the NVIDIA runtime is not the default; `DEVICE_ID_STRATEGY` default `uuid` |
| OpenSearch install <https://docs.opensearch.org/latest/install-and-configure/install-opensearch/index/> | `vm.max_map_count` at least 262144, set "on the host machine" even with the container image; on Kubernetes an init container can set it |
| nginx official image <https://github.com/docker-library/docs/blob/master/nginx/content.md> | `/etc/nginx/templates/*.template` through `envsubst` into `/etc/nginx/conf.d` (finding F1) |
| GitHub-hosted runners <https://docs.github.com/en/actions/reference/runners/github-hosted-runners> | `ubuntu-latest`: 4 CPU, 16 GB RAM, 14 GB SSD (public repo); 2 CPU, 8 GB (private) |

Not read, stated from memory, to be read by the item that applies them: the StatefulSet
`persistentVolumeClaimRetentionPolicy` page and the kubectl version-skew policy (both K8S-2/K8S-3).

## 2. Service map: the `standard` chain (base file plus production overlay), 21 services

Rules that hold for every row, so the rows do not repeat them:

- **Names.** Workloads are `<fullname>-<component>`. **Services keep the compose service name**
  (`postgres`, `redis`, `minio`, `opensearch`, `backend`, `ot-engine`, `internal-rpc`, `frontend`,
  `flower`, `docs`): the frontend's nginx config and the engine name inside a live-session token
  carry those names (`frontend/nginx.conf`, `map $eng $live_upstream`). Consequence, documented by
  K8S-4: one release per namespace.
- **Backend image pods** (`opentranscribe-backend`): user 1000, group 999 (`useradd -u 1000`,
  `groupadd -r`), `fsGroup: 999`, writable root filesystem (compose does not set `read_only`;
  beat writes `/app/celerybeat-schedule`), `TEMP_DIR=/app/temp`.
- **Every container:** `allowPrivilegeEscalation: false` (compose `no-new-privileges`),
  `capabilities.drop: [ALL]`, `seccompProfile: RuntimeDefault`, `runAsNonRoot: true`,
  `automountServiceAccountToken: false`, resource requests from `resources.<component>`.
- **Probes.** The compose health check becomes a `startupProbe` (period 5 s, `failureThreshold` =
  compose `start_period` / 5), then the same check as `readinessProbe` and `livenessProbe` with the
  compose interval, timeout and retries. The API is the one exception (two endpoints).
- **Environment.** Every backend-image pod takes `envFrom` the chart ConfigMap (the `env:` map plus
  the host names below) and the Secret (section 5). The compose host variables become fixed
  ConfigMap entries: `POSTGRES_HOST=postgres`, `POSTGRES_PORT=5432`, `MINIO_HOST=minio`,
  `MINIO_PORT=9000`, `REDIS_HOST=redis`, `REDIS_PORT=6379`, `OPENSEARCH_HOST=opensearch`,
  `OPENSEARCH_PORT=9200`, `OT_ENGINE_URL=http://ot-engine:8710`, `MODEL_BASE_DIR=/app/models`,
  `HF_HUB_DISABLE_TELEMETRY`, `DO_NOT_TRACK`, `DENO_NO_UPDATE_CHECK`, `TENANCY_MODE`, and from the
  production overlay `RUN_MIGRATIONS_ON_STARTUP=false`, `RATE_LIMIT_TRUSTED_PROXIES`. An external
  endpoint (section 4) replaces the host and port.
- **Start order.** Compose `depends_on` becomes init containers (section 7, question 1), never a
  hook and never a sleep loop: a one-shot check that exits non-zero, which the kubelet retries.
- **Secret files.** `ot_engine_internal_secret` is mounted at
  `/run/secrets/ot_engine_internal_secret` (`OT_ENGINE_INTERNAL_SECRET_FILE`) in every pod marked
  S; `ot_live_token_key` at `/run/secrets/ot_live_token_key` in every pod marked L.

| # | Compose service | Kind | Image | Command | Port | Probe (compose check) | Mounts | Runs as | Notes |
|---|---|---|---|---|---|---|---|---|---|
| 1 | `postgres` | StatefulSet, 1, Service `postgres` | `postgres:17.12-alpine` | `postgres -c shared_buffers=...` (the ten `-c` flags, each from `postgres.config.*`) | 5432 | exec `pg_isready -U $POSTGRES_USER`; start 60 s | claim `data` at `/var/lib/postgresql/data`, with `PGDATA=/var/lib/postgresql/data/pgdata` (a fresh claim holds `lost+found`) | 70:70 (`id postgres` in the image), `fsGroup: 70` | The image starts as root and steps down; `runAsUser` makes it start as 70 |
| 2 | `minio` | StatefulSet, 1, Service `minio` | `pgsty/silo:RELEASE.2026-10-26T00-00-00Z` | `server /data --console-address ":9001"` | 9000, 9001 | HTTP `/minio/health/live` on 9000; start 60 s | claim `data` at `/data` | 1000:1000, `fsGroup: 1000` (compose runs it as root: verified by the CPU install, check C2) | Env: the five `MINIO_*` lines of compose plus the root credential |
| 3 | `minio-init` | **No workload.** Init container `archive-credentials` of the engine pod (question 1) | same as `minio` | The compose entrypoint script, unchanged, from `files/minio-init.sh` | none | none (init) | `emptyDir` (memory) `archive-credentials` at `/run/ot-engine-archive`; `emptyDir` (memory, 8Mi) at `/tmp` | 1000:999, no added capability (compose: root with `CHOWN`, `DAC_OVERRIDE`, `FOWNER`; check C2) | `readOnlyRootFilesystem: true`; its eleven `OT_*`/`MC_CONFIG_DIR` variables; skipped when `engine.liveArchive.provision` is false |
| 4 | `redis` | StatefulSet, 1, Service `redis` | `redis:8.2.11-alpine3.22` | the compose `sh -c` (password when `REDIS_PASSWORD` is set) | 6379 | exec `redis-cli [-a $REDIS_PASSWORD] ping` | claim `data` at `/data` | 999:1000 (`id redis`), `fsGroup: 1000` | |
| 5 | `opensearch` | StatefulSet, 1, Service `opensearch` | `opensearchproject/opensearch:3.10.1` | image default | 9200, 9600 | exec `curl -fsS http://localhost:9200`; start 60 s | claim `data` at `/usr/share/opensearch/data`; shared claim `models`, subPath `opensearch-synonyms`, at `/usr/share/opensearch/config/analysis`, read-only | 1000:1000 (image `User=1000`), `fsGroup: 1000` | The ten base settings and the ten production-overlay settings as env. `bootstrap.memory_lock` is a value, default `false` in the chart: a pod cannot raise `memlock` (compose `ulimits`), so the chart sets requests equal to limits instead. Opt-in init container `sysctl` (question 7) |
| 6 | `migrate` | **No workload.** Init container `migrate` of the API pod (question 1) | backend | `python -m app.startup.migrate` | none | none (init) | none | 1000:999 | Exit codes 0, 1, 3, 4 (`backend/app/startup/migrate.py`) |
| 7 | `backend` | Deployment `api`, `replicas.api`, Service `backend` | backend | image default (`/app/scripts/api-start.sh`) | 8080 | startup HTTP `/health/live` (600 s); readiness HTTP `/health/ready`; liveness HTTP `/health/live`; 10 s, timeout 4 s, 5 failures | `models` subPaths: `huggingface` at `/home/appuser/.cache/huggingface`, `opensearch-synonyms` at `/search-synonyms`, `password-blocklist` at `/app/models/password-blocklist` (ro), `engine/licences` at `/model-licences`; `scratch` at `/scratch/opentranscribe`; `app-data` at `/app/data`; `audit-logs` at `/var/log/opentranscribe` | 1000:999 | S, L. Init containers: `wait-postgres`, then `migrate`. The 8 `UVICORN_*`/`DB_*` lines come from `env:` |
| 8 | `celery-worker` | Deployment `worker-gpu`, `replicas.workerGpu` | backend | `celery -A app.core.celery worker --loglevel=info -Q gpu --pool=threads --concurrency=1 --max-tasks-per-child=100000 --hostname gpu-transcription@%h -E` | none | exec `python3 scripts/celery_pool_healthcheck.py gpu-transcription@$HOSTNAME`; start 120 s; 30 s, 10 s, 3 | `models`/`huggingface`; `scratch` | 1000:999 | S. `terminationGracePeriodSeconds: 30` (`OT_STOP_GRACE_GPU`). Holds no GPU: the engine does |
| 9 | `celery-download-worker` | Deployment `worker-download` | backend | `... -Q download --concurrency=5 --max-tasks-per-child=10 --hostname media-downloader@%h -E` | none | same script, `media-downloader@$HOSTNAME`; start 40 s | `models`/`huggingface` | 1000:999 | S |
| 10 | `celery-cpu-worker` | Deployment `worker-cpu` | backend | `... -Q cpu,utility,voiceprint-upgrade --concurrency=8 --max-tasks-per-child=20 --hostname cpu-processor@%h -E` | none | same, `cpu-processor@$HOSTNAME`; start 120 s | `models`/`huggingface`; `scratch`; `app-data`; `audit-logs` | 1000:999 | S. Grace 30 s. The `ENGINE_GPU_CARDS` line and the `utility` GPU reservation of `docker-compose.gpu.yml` are not mapped: the admin GPU panel reads each engine's card from the fleet registry |
| 11 | `celery-redaction` | Deployment `worker-redaction` | backend | `nice -n 10 celery ... -Q redaction --pool=threads --concurrency=2 --max-tasks-per-child=200 --hostname redaction@%h -E` | none | same, `redaction@$HOSTNAME`; start 60 s | none | 1000:999 | S. Grace 30 s. `PRELOAD_REDACTION_MODELS`, `REDACTION_PII_USE_GLINER` |
| 12 | `celery-cloud-asr-worker` | Deployment `worker-cloud-asr` | backend | `... -Q cloud-asr,engine --concurrency=16 --max-tasks-per-child=50 --hostname cloud-asr@%h -E` | none | same, `cloud-asr@$HOSTNAME`; start 40 s | `scratch` | 1000:999 | S |
| 13 | `celery-nlp-worker` | Deployment `worker-nlp` | backend | `... -Q nlp,celery --concurrency=4 --max-tasks-per-child=50 --hostname ai-nlp@%h -E` | none | same, `ai-nlp@$HOSTNAME`; start 40 s | none | 1000:999 | S |
| 14 | `celery-embedding-worker` | Deployment `worker-embedding` | backend | `... -Q embedding --concurrency=1 --max-tasks-per-child=500 --hostname search-indexer@%h -E` | none | same, `search-indexer@$HOSTNAME`; start 120 s | `scratch`; `models`/`huggingface` (production overlay) | 1000:999 | S |
| 15 | `celery-beat` | Deployment `beat`, **1 replica, `Recreate`**, no replicas value | backend | `celery -A app.core.celery beat --loglevel=info` | none | exec: the compose `python3 -c` (schedule file younger than 300 s); start 40 s | none | 1000:999 | Two beats would send every schedule twice |
| 16 | `celery-worker-gpu-scaled` | **No workload** | | | | | | | Profile `gpu-scale` only, so not in the `standard` chain; in the chart `replicas.workerGpu` does its job (plan 14, Design) |
| 17 | `internal-rpc` | Deployment `internal-rpc`, Service `internal-rpc` | backend | `python -m app.internal_rpc` | 8720 (gRPC) | TCP 8720; start 20 s; 15 s, 5 s, 3 | none | 1000:999 | S, L. Cluster-internal only |
| 18 | `ot-engine` | Deployment `engine`, **1 replica, `Recreate`**, Service `ot-engine` | `opentranscribe-engine` | image default (`ot-engine serve`) | 8710 (HTTP), 8711 (gRPC) | startup and liveness exec `ot-engine healthcheck`; readiness exec `ot-engine healthcheck --ready`; 15 s, 5 s, 3; start `engine.startupSeconds` | `archive-credentials` (ro); `scratch` (ro); claim `engine-spool` at `/var/lib/ot-engine/spool`; claim `playback-cache` at `/scratch/playback`; `models` subPath `engine` at `/models/engine`; the same or `engine.models.sharedExistingClaim` at `/models/engine-shared` (ro); `liveKeys.existingConfigMap` at `/run/live-keys` (ro); `emptyDir` (memory, 64Mi) at `/tmp` | 1000:999, `fsGroup: 999` | S. `readOnlyRootFilesystem: true`. Env: the twelve `OT_ENGINE__*` lines; with `gpu.enabled` also the eight lines of `docker-compose.engine-gpu.yml`, `CUDA_DEVICE_ORDER=PCI_BUS_ID`, `resources.limits[gpu.resourceName]: 1` and `runtimeClassName`. Without it `OT_ENGINE__GPU__PROFILE=cpu`, as the base file |
| 19 | `frontend` | Deployment `frontend`, Service `frontend` | `opentranscribe-frontend` | image default | 8080 | HTTP `/` on 8080; start 30 s; 10 s, 5 s, 5 | none | 101:101 (`id nginx`) | `FLOWER_USER`, `FLOWER_PASSWORD`, `NODE_ENV=production`. The Ingress points here. Finding F1 |
| 20 | `flower` | Deployment `flower`, Service `flower`, `flower.enabled` | backend | the compose command with `$(FLOWER_USER):$(FLOWER_PASSWORD)` (Kubernetes expands `$(VAR)`) | 5555 | HTTP `/flower/healthcheck`; start 30 s; 30 s, 10 s, 3 | claim `flower-data` at `/app/temp` | 1000:999 | `CELERY_BROKER_URL` built from the Redis values |
| 21 | `docs` | Deployment `docs`, Service `docs`, `docs.enabled` | `opentranscribe-docs` | image default | 8080 | HTTP `/docs/` on 8080; start 15 s; 30 s, 5 s, 3 | none | 101:101 | `NODE_ENV=production` |

Counts: 21 services; 18 workloads (4 StatefulSets, 14 Deployments); 3 with no workload, each with
its reason (rows 3, 6, 16).

## 3. Volumes

| Chart volume | Compose volume | Mounted by | Access | Class value |
|---|---|---|---|---|
| `data` (x4, `volumeClaimTemplates`) | `postgres_data`, `minio_data`, `redis_data`, `opensearch_data` | its StatefulSet | ReadWriteOnce | `<service>.persistence.storageClass` |
| `scratch` | `pipeline_scratch` | API, gpu, cpu, cloud-asr and embedding workers (rw), engine (ro) | shared | `sharedStorage.storageClass` |
| `models` | the `MODEL_CACHE_DIR` tree, same sub-directories | API, gpu, download, cpu and embedding workers, engine, search | shared | `sharedStorage.storageClass` |
| `app-data` | `app_data` | API, cpu worker | shared | `sharedStorage.storageClass` |
| `audit-logs` | `audit_fallback_logs` | API, cpu worker | shared | `sharedStorage.storageClass` |
| `engine-spool`, `playback-cache` | `engine_spool`, `playback_cache` | engine | ReadWriteOnce | `engine.persistence.storageClass` |
| `flower-data` | `flower_data` | flower | ReadWriteOnce | `flower.persistence.storageClass` |
| none (`emptyDir`, memory) | `engine_archive_credentials` | engine pod only | | |

`helm uninstall` removes a chart-owned claim and never a `volumeClaimTemplates` claim. Both are
values (section 4, `persistence.keepOnUninstall`): the default keeps data, the test installs
delete it, so "uninstall leaves no volume" is provable without making data loss the default.

## 4. Values tree (`values.yaml` is the `standard` footprint)

One line per value. Every string value is quoted in the file; integers that could be re-typed by
`--set` are strings converted with `int` in the template (Helm values guide).

```yaml
nameOverride: ""                      # nameOverride replaces the chart name in resource names.
fullnameOverride: ""                  # fullnameOverride replaces the whole workload name prefix (Services keep fixed names).
commonLabels: {}                      # commonLabels are added to every resource.
podAnnotations: {}                    # podAnnotations are added to every pod.
imagePullSecrets: {}                  # imagePullSecrets is a map of name to true; rendered as the pull-secret list.
nodeSelector: {}                      # nodeSelector applies to every pod except the engine.
tolerations: {}                       # tolerations is a map of name to toleration, for every pod except the engine.

image:
  registry: "docker.io"               # image.registry is the registry of the four application images.
  namespace: "davidamacey"            # image.namespace is the repository prefix (contract C12).
  tag: ""                             # image.tag overrides the tag; empty means the chart's appVersion (= VERSION).
  pullPolicy: "IfNotPresent"          # image.pullPolicy is the pull policy of every container.
  backend: "opentranscribe-backend"   # image.backend is the repository of the API, workers, beat, flower, internal-rpc and migrate.
  frontend: "opentranscribe-frontend" # image.frontend is the repository of the web server.
  docs: "opentranscribe-docs"         # image.docs is the repository of the docs site.
  engine: "opentranscribe-engine"     # image.engine is the repository of the engine (CUDA build; it also runs the CPU profile).
  postgres: "postgres:17.12-alpine"   # image.postgres is the full reference compose pins (K8S-2 adds CTR-3's digest).
  minio: "pgsty/silo:RELEASE.2026-10-26T00-00-00Z"   # image.minio is the full reference compose pins.
  redis: "redis:8.2.11-alpine3.22"    # image.redis is the full reference compose pins.
  opensearch: "opensearchproject/opensearch:3.10.1"  # image.opensearch is the full reference compose pins.

serviceAccount:
  create: true                        # serviceAccount.create makes one ServiceAccount for all pods.
  name: ""                            # serviceAccount.name is the account to use; empty means the fullname.

existingSecret: ""                    # existingSecret names the Secret of section 5; required unless testSecret.create.
testSecret:
  create: false                       # testSecret.create generates the Secret with random values; test installs only.
liveKeys:
  existingConfigMap: ""               # liveKeys.existingConfigMap holds <kid>.pub.pem files; empty disables live sessions (503).

env: {}                               # env is a map of application setting (its D5 name) to value, passed unchanged into the ConfigMap.
secretEnv: {}                         # secretEnv is a map of setting name to key in existingSecret, for credentials beyond section 5.

replicas:
  api: "1"                            # replicas.api is the API pod count.
  frontend: "1"                       # replicas.frontend is the web server pod count.
  workerGpu: "1"                      # replicas.workerGpu is the count of the worker that feeds the engine (queue gpu).
  workerDownload: "1"                 # replicas.workerDownload is the count for queue download.
  workerCpu: "1"                      # replicas.workerCpu is the count for queues cpu, utility, voiceprint-upgrade.
  workerRedaction: "1"                # replicas.workerRedaction is the count for queue redaction.
  workerCloudAsr: "1"                 # replicas.workerCloudAsr is the count for queues cloud-asr, engine.
  workerNlp: "1"                      # replicas.workerNlp is the count for queues nlp, celery.
  workerEmbedding: "1"                # replicas.workerEmbedding is the count for queue embedding.

concurrency:                          # concurrency.<worker> is that worker's --concurrency (compose defaults).
  workerGpu: "1"
  workerDownload: "5"
  workerCpu: "8"
  workerRedaction: "2"
  workerCloudAsr: "16"
  workerNlp: "4"

resources: {}                         # resources.<component> is that container's requests and limits; the chart ships a request for each of the 18 workloads (FP-1's measured table).

gpu:
  enabled: false                      # gpu.enabled makes the engine request one GPU and run its GPU profile.
  resourceName: "nvidia.com/gpu"      # gpu.resourceName is the device plugin's resource, set in resources.limits.
  runtimeClassName: ""                # gpu.runtimeClassName is the engine pod's RuntimeClass; "nvidia" where it is not the default runtime.
  profile: "auto"                     # gpu.profile is OT_ENGINE__GPU__PROFILE when gpu.enabled.
  nodeSelector: {}                    # gpu.nodeSelector places the engine pod.
  tolerations: {}                     # gpu.tolerations is a map of name to toleration for the engine pod.

engine:
  cpuProfile: "server"                # engine.cpuProfile is OT_ENGINE__CPU__PROFILE.
  catalogProfile: "self_hosted"       # engine.catalogProfile is OT_ENGINE__CATALOG__PROFILE.
  startupSeconds: "300"               # engine.startupSeconds bounds the engine's startup probe.
  env: {}                             # engine.env is a map of further OT_ENGINE__* settings.
  persistence:
    storageClass: ""                  # engine.persistence.storageClass is the class of the spool and playback claims.
    spoolSize: "20Gi"                 # engine.persistence.spoolSize is the decoded-audio spool claim.
    playbackSize: "20Gi"              # engine.persistence.playbackSize is the playback cache claim.
  models:
    sharedExistingClaim: ""           # engine.models.sharedExistingClaim is a read-only claim of provisioned model sets, mounted at /models/engine-shared.
  liveArchive:
    provision: true                   # engine.liveArchive.provision runs the archive-credentials init container (needs the in-chart or an external MinIO admin).
    existingSecret: ""                # engine.liveArchive.existingSecret holds access_key and secret_key when provision is false.

sharedStorage:
  storageClass: ""                    # sharedStorage.storageClass is the class of scratch, models, app-data and audit-logs.
  accessMode: "ReadWriteMany"         # sharedStorage.accessMode is ReadWriteMany, or ReadWriteOnce on a one-node cluster.
  scratchSize: "50Gi"                 # sharedStorage.scratchSize is the pipeline scratch claim.
  modelsSize: "20Gi"                  # sharedStorage.modelsSize is the model cache claim.
  modelsExistingClaim: ""             # sharedStorage.modelsExistingClaim uses a provisioned model claim instead of creating one.
  appDataSize: "1Gi"                  # sharedStorage.appDataSize is the erasure-journal claim.
  auditLogsSize: "1Gi"                # sharedStorage.auditLogsSize is the audit fallback-log claim.

persistence:
  keepOnUninstall: true               # persistence.keepOnUninstall keeps every claim on helm uninstall (resource-policy keep; StatefulSet retention Retain).

postgres:
  enabled: true                       # postgres.enabled runs the in-chart database.
  external:
    host: ""                          # postgres.external.host is the database host when enabled is false.
    port: "5432"                      # postgres.external.port is its port.
  config: {}                          # postgres.config is a map of server setting to value (the ten -c flags; compose defaults).
  persistence:
    storageClass: ""                  # postgres.persistence.storageClass is the data claim's class.
    size: "20Gi"                      # postgres.persistence.size is the data claim's size.
redis:
  enabled: true                       # redis.enabled runs the in-chart Redis.
  external:
    host: ""                          # redis.external.host is the Redis host when enabled is false.
    port: "6379"                      # redis.external.port is its port.
  persistence:
    storageClass: ""                  # redis.persistence.storageClass is the data claim's class.
    size: "2Gi"                       # redis.persistence.size is the data claim's size.
minio:
  enabled: true                       # minio.enabled runs the in-chart object store.
  external:
    host: ""                          # minio.external.host is the S3 endpoint host when enabled is false.
    port: "9000"                      # minio.external.port is its port.
  persistence:
    storageClass: ""                  # minio.persistence.storageClass is the data claim's class.
    size: "100Gi"                     # minio.persistence.size is the data claim's size.
opensearch:
  enabled: true                       # opensearch.enabled runs the in-chart search service.
  external:
    host: ""                          # opensearch.external.host is the search host when enabled is false.
    port: "9200"                      # opensearch.external.port is its port.
  javaOpts: "-Xms4g -Xmx4g"           # opensearch.javaOpts is OPENSEARCH_JAVA_OPTS (the compose default; the ci files use 2g).
  memoryLock: false                   # opensearch.memoryLock is bootstrap.memory_lock; needs a node that grants memlock.
  sysctlInit:
    enabled: false                    # opensearch.sysctlInit.enabled adds a privileged init container that sets vm.max_map_count=262144.
  persistence:
    storageClass: ""                  # opensearch.persistence.storageClass is the data claim's class.
    size: "20Gi"                      # opensearch.persistence.size is the data claim's size.

flower:
  enabled: true                       # flower.enabled runs the task monitor.
  urlPrefix: "flower"                 # flower.urlPrefix is its path prefix behind the web server.
  persistence:
    storageClass: ""                  # flower.persistence.storageClass is its claim's class.
    size: "1Gi"                       # flower.persistence.size is its claim's size.
docs:
  enabled: true                       # docs.enabled runs the bundled docs site.

ingress:
  enabled: false                      # ingress.enabled creates one Ingress to the frontend Service.
  className: ""                       # ingress.className is the IngressClass.
  annotations: {}                     # ingress.annotations are passed through; none by default.
  hosts: {}                           # ingress.hosts is a map of host name to path (default "/").
  tlsSecretName: ""                   # ingress.tlsSecretName is the TLS Secret for those hosts.
```

Values files: `values-scale.yaml` sets only `replicas.*` (workers, API, frontend) and leaves
`sharedStorage.accessMode` at `ReadWriteMany`. `ci/cpu-values.yaml` and `ci/gpu-values.yaml` set
`testSecret.create: true`, `sharedStorage.accessMode: "ReadWriteOnce"`,
`persistence.keepOnUninstall: false`, `flower.enabled: false`, `docs.enabled: false`, small sizes,
`engine.models.sharedExistingClaim` and `sharedStorage.modelsExistingClaim` (section 8); the GPU
file adds `gpu.enabled: true` and `gpu.runtimeClassName: "nvidia"`.

**Engine replicas are not a value in chart 0.x.** A live session is bound to one engine by name
(the token and nginx's `map`); replicas behind one Service would break that. More engines need
one named workload each: after the chart has run on a multi-node GPU cluster (D10 item 1).

`values.schema.json` rules K8S-2 writes (each with a failing case for the static step): exactly
one of `existingSecret` / `testSecret.create`; `<service>.external.host` required when
`<service>.enabled` is false; `sharedStorage.accessMode` in the two allowed values;
`image.tag` never `latest`; `gpu.resourceName` non-empty when `gpu.enabled`.

## 5. `existingSecret`: the key list

Sources: the two compose `secrets:`, what the manager generates
(`scripts/lib/engine-overlay.sh`, `scripts/lib/live_keys.sh`, `scripts/lib/service-credentials.sh`)
and the credentials of the basic settings tier (`env-classification.tsv`, 20 basic names, of
which 10 are credentials).

| Key | Passed as | Used by | How to make it |
|---|---|---|---|
| `ot_engine_internal_secret` | **file** `/run/secrets/ot_engine_internal_secret` | API, every worker, internal-rpc, engine | 32 random bytes as hex (`engine-overlay.sh`) |
| `ot_live_token_key` | **file** `/run/secrets/ot_live_token_key` | API, internal-rpc | `openssl genpkey -algorithm ed25519`; its public half goes into `liveKeys.existingConfigMap` as `<kid>.pub.pem` (`live_keys.sh` names the kid). Optional: absent means live sessions answer 503 |
| `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB` | env | postgres, every backend-image pod | operator's choice |
| `REDIS_PASSWORD` | env | redis, every backend-image pod, engine (`OT_ENGINE__LIVE__REDIS_URL`, built in the template with `$(REDIS_PASSWORD)`) | random |
| `MINIO_ROOT_USER`, `MINIO_ROOT_PASSWORD` | env | minio, every backend-image pod, the `archive-credentials` init container | random |
| `MINIO_KMS_SECRET_KEY` | env | minio | `opentranscribe-key:<openssl rand -base64 32>` (`service-credentials.sh`) |
| `OPENSEARCH_ADMIN_PASSWORD` | env, as `OPENSEARCH_INITIAL_ADMIN_PASSWORD` | opensearch | random, meeting the search service's strength rule |
| `OPENSEARCH_PASSWORD` | env | every backend-image pod | the same value |
| `JWT_SECRET_KEY` | env | every backend-image pod | random |
| `ENCRYPTION_KEY` | env | every backend-image pod | random; losing it loses every stored credential |
| `FLOWER_PASSWORD` | env | flower, frontend | `openssl rand -hex 16` |
| `INITIAL_ADMIN_PASSWORD` | env | the `migrate` init container (seed) | operator's choice; `INITIAL_ADMIN_EMAIL` is not secret and goes in `env:` |

15 keys, 2 of them files. Provider keys (LLM, cloud ASR, SMTP, OIDC and the like) are admin-UI
settings stored encrypted in the database (197 names classed `admin:`); an operator who still
wants one from the environment maps it with `secretEnv`. `POSTGRES_APP_PASSWORD` (class
`reference`) is also a `secretEnv` entry.

## 6. Template files K8S-2 creates

Under `deploy/helm/opentranscribe/`:

| File | Holds |
|---|---|
| `Chart.yaml` | `apiVersion: v2`, version `0.1.0`, `appVersion` = `VERSION`, `kubeVersion: ">=1.32.0-0"` (StatefulSet claim retention) |
| `values.yaml`, `values-scale.yaml`, `values.schema.json` | Section 4 |
| `ci/cpu-values.yaml`, `ci/gpu-values.yaml` | The two test installs |
| `files/minio-init.sh` | The compose `minio-init` script with `$$` written as `$`; the parity test compares the two |
| `templates/_helpers.tpl` | `opentranscribe.name`, `.fullname`, `.labels`, `.selectorLabels`, `.serviceAccountName`, `.image` (registry, namespace, repository, tag), `.backendEnv`, `.secretName`, `.waitInit` (the one-shot wait init container), `.podSecurity` |
| `templates/NOTES.txt` | How to reach the frontend; the one-release-per-namespace rule |
| `templates/serviceaccount.yaml` | The ServiceAccount, token not mounted |
| `templates/configmap.yaml` | The `env:` map and the fixed host names |
| `templates/minio-init-configmap.yaml` | `files/minio-init.sh` |
| `templates/test-secret.yaml` | The generated Secret, only when `testSecret.create` |
| `templates/ingress.yaml` | The optional Ingress |
| `templates/scratch-pvc.yaml`, `models-pvc.yaml`, `app-data-pvc.yaml`, `audit-logs-pvc.yaml`, `engine-spool-pvc.yaml`, `playback-cache-pvc.yaml`, `flower-data-pvc.yaml` | One claim each |
| `templates/postgres-statefulset.yaml`, `postgres-service.yaml` | Row 1 |
| `templates/minio-statefulset.yaml`, `minio-service.yaml` | Row 2 |
| `templates/redis-statefulset.yaml`, `redis-service.yaml` | Row 4 |
| `templates/opensearch-statefulset.yaml`, `opensearch-service.yaml` | Row 5 |
| `templates/api-deployment.yaml`, `api-service.yaml` | Rows 6 and 7 |
| `templates/worker-deployment.yaml` | Rows 8 to 14: one file ranging over one worker table in `_helpers.tpl` (name, queues, pool, hostname, start seconds, mounts). Seven copies of one Deployment would be the duplicate the standards forbid; the file still holds one resource kind |
| `templates/beat-deployment.yaml` | Row 15 |
| `templates/internal-rpc-deployment.yaml`, `internal-rpc-service.yaml` | Row 17 |
| `templates/engine-deployment.yaml`, `engine-service.yaml` | Rows 3 and 18 |
| `templates/frontend-deployment.yaml`, `frontend-service.yaml` | Row 19 |
| `templates/flower-deployment.yaml`, `flower-service.yaml` | Row 20 |
| `templates/docs-deployment.yaml`, `docs-service.yaml` | Row 21 |
| `templates/tests/test-api-ready.yaml` | `helm test`: `http_probe.py` against `http://backend:8080/health/ready`, backend image |
| `templates/tests/test-frontend.yaml` | `helm test`: the same probe against `http://frontend:8080/`, which proxies `/health` to the API |

## 7. The nine questions

**1. How migration and bucket set-up run: init containers, no hook.**

- `migrate` is an init container of the API pod, after a one-shot `wait-postgres`
  (`pg_isready` is not in the backend image, so it is `python -m app.startup.migrate` itself: it
  waits `DB_STARTUP_WAIT_S` and exits 4, and the kubelet restarts it). It meets both constraints
  of plan 14: the in-chart database exists by then, and `--wait` sees the API ready only after
  the schema is at head. Read in `migrate.py`: the runner's advisory lock serialises two
  migrators and "the second finds the database at head"; exit 3 is a lock timeout. So
  `replicas.api` above 1, and a rolling upgrade, are safe: each new pod runs it, one does the
  work. Exit 1 (a failed migration) restarts with back-off and keeps the pod not ready, which is
  what `--wait` then reports.
- Workers, beat and internal-rpc get one init container, `wait-schema`: a single
  `python3 -I /app/scripts/http_probe.py --max-time 4 http://backend:8080/health/ready`. It is the
  compose `depends_on: migrate` and `backend: service_healthy` in one check. No loop: the
  kubelet's restart is the retry.
- Bucket set-up is the `archive-credentials` init container of the engine pod, sharing a memory
  `emptyDir` with the engine. The compose comment already says the volume is disposable ("the
  next start generates a new secret and re-sets the user"), so no claim is needed; the script
  also creates the bucket (`mc mb --ignore-existing`). It fails, and is retried, until MinIO
  answers. This is safe because the engine is one replica with `Recreate`.

**2. Shared volumes.** Section 3. `pipeline_scratch` must stay a real shared volume: workers hand
a preprocessed WAV to each other and to the engine through it, and the engine hand-off is a hard
link, which needs one filesystem. `app_data` (the erasure journal) and `audit_fallback_logs` are
written by the API and the CPU worker: shared claims. `engine_archive_credentials`: no volume
(question 1). The search synonyms directory is a sub-directory of `models`. None can be replaced
by the object store.

**3. Shared model cache: one shared claim, `models`, laid out like `MODEL_CACHE_DIR`.** The API
and the engine need the same tree at the same time: the API writes `engine/licences` and the
engine reads `engine/`; the API writes the synonyms and the search service reads them. An init
step per pod cannot do that. The chart never downloads a model: the operator provisions the claim
(`scripts/download-models.sh` into it; K8S-4 documents the Job) or passes
`sharedStorage.modelsExistingClaim`.

**4. Secret keys.** Section 5.

**5. CPU install: not measured, needs a run.** The file is one AMI excerpt of at most 60 s from
the licensed corpus. The wait bound is three times the measured time, and at least 120 s. The
coordinator runs once, with the host otherwise idle, the recipe in section 9 (M1) and writes the
two numbers here. Until then K8S-3 uses 900 s and the leg records "bound not measured".

**6. k3d GPU image.** Section 8. The engine image carries its own cuBLAS 13 and takes the driver
libraries from the NVIDIA runtime, so the node image needs the container toolkit, not CUDA
libraries. The base follows the k3d guide: `nvcr.io/nvidia/cuda:<13.x>-base-ubuntu24.04` (the
13.x tag matching the engine's cuBLAS 13.10, chosen and pinned by K8S-3 with CTR-3's rules), the
k3s stage `rancher/k3s:v1.35.5-k3s1` (the default of the installed k3d), device plugin v0.17.1.

**7. Search service on k3d.** A k3d node is a container on the host kernel, and
`vm.max_map_count` is not namespaced: the node has the host's value. This host has 1048576, above
the 262144 minimum, so the installs need nothing here. The chart documents the node prerequisite
and offers `opensearch.sysctlInit.enabled` (a privileged init container, the one stated pod
security exception, off by default, never set in the `ci/` files). The install scripts check the
host value first and stop with exit 3 and the `sysctl` line when it is below 262144. They never
set it. Value on a CI runner: check M2.

**8. CI runner limits: the static step runs in CI; the CPU install does not, in this release.**
A public-repository `ubuntu-latest` runner has 4 CPU, 16 GB RAM and 14 GB SSD. The CPU install
needs the four application images plus four data images and the engine models on that disk
before any pod starts; the backend and engine images alone are several GB each (CTR-3 records
the sizes), and CI has no model cache. Memory is unmeasured (FP-1 measures per container). It
runs in the rehearsal (scenario H) and once in development. K8S-3 revisits when FP-1's table and
CTR-3's sizes exist: the rule is images + models under 10 GB and peak memory under 12 GB.

**9. Tool versions.** One version each; K8S-3 adds the image digest or binary checksum in
`tool-versions.env`.

| Tool | Version | Where it runs | Note |
|---|---|---|---|
| k3d | v5.9.0 | host, steps 2 and 3 | installed (`~/.local/bin/k3d`) |
| k3s node image | v1.35.5-k3s1 | in k3d | k3d's default; the GPU image builds on the same tag |
| Helm | v4.3.x | host, steps 2 and 3 | installed v4.3.0. `--wait` alone is the `watcher` strategy |
| chart-testing | v3.15.0 (`quay.io/helmpack/chart-testing`) | image, step 1 | carries a Helm **v3**. The chart is `apiVersion: v2` and must lint with both; step 1 also runs `helm lint --strict` with this image's Helm, and steps 2 and 3 install with Helm 4 |
| kubeconform | v0.8.0 (`ghcr.io/yannh/kubeconform`) | image, step 1 | `-kubernetes-version 1.35.5 -strict` |
| helm-docs | v1.16.1 (`jnorwood/helm-docs`) | image, step 1 | checks the values table of K8S-4's page |
| kubectl | v1.37.3 (installed) | host | two minors above the cluster. The scripts print the skew and continue; a failure traced to it is fixed by pinning the client, not by moving the cluster |
| NVIDIA device plugin | v0.17.1 (`nvcr.io/nvidia/k8s-device-plugin`) | in the GPU node image | the k3d guide's v0.15.0-rc.2 is a release candidate from 2024 |
| trivy | 0.76.2 (installed) | host, step 1 | `trivy config` |

Version tags of kubeconform, helm-docs and chart-testing were read from each project's latest
release page on 2026-12-17; K8S-3 confirms them when it records the digests.

## 8. The two install scripts on k3d v5.9.0 (design; K8S-3 writes them)

Files under `deploy/helm/tests/`: `lib/cluster.sh` (shared), `install-cpu.sh`, `install-gpu.sh`,
`k3s-nvidia/Dockerfile`, `k3s-nvidia/device-plugin.yaml`. Both scripts take no fixed host port,
write nothing outside their run directory (`.claude/tmp/helm-<run id>/`), and never touch
`~/.kube/config`.

**Shared steps (`lib/cluster.sh`), in order:**

1. **Tools.** Compare `k3d version`, `helm version --short`, `kubectl version --client` with
   `tool-versions.env`; a missing or other-major tool stops with exit 3 and its install line.
2. **Host checks.** `sysctl -n vm.max_map_count` at least 262144, else exit 3. Docker reachable.
3. **Name and label.** `name=ot-helm-<cpu|gpu>-<8 random hex>`. The label
   `org.opentranscribe.test=helm-chart` goes on the node container with `--runtime-label`.
4. **Trap, set before the cluster exists.** On every exit: stop the port-forward by its own PID;
   then, only if `docker inspect k3d-$name-server-0` shows that label, `k3d cluster delete $name`
   (one name, never `--all`); then remove the run directory. On failure, before the delete, it
   writes `kubectl get pods,events -A`, `describe` and logs of non-ready pods to the wave's log
   directory.
5. **Create.**

   ```bash
   k3d cluster create "$name" --servers 1 --agents 0 --no-lb \
     --kubeconfig-update-default=false --kubeconfig-switch-context=false \
     --runtime-label "org.opentranscribe.test=helm-chart@server:0" \
     --k3s-arg "--disable=traefik@server:0" --k3s-arg "--disable=servicelb@server:0" \
     --k3s-arg "--disable=metrics-server@server:0" \
     --volume "$MODEL_CACHE_DIR:/ot-models:ro@server:0" \
     --wait --timeout 180s "${extra[@]}"
   k3d kubeconfig write "$name" --output "$run_dir/kubeconfig"   # then: export KUBECONFIG
   ```

   `--no-lb`: nothing needs a host port. `--timeout` rolls the cluster back if it is not ready
   (k3d: "Rollback changes if cluster couldn't be created in specified duration").
6. **Images.** `helm template` with the leg's values, list every `image:`, and
   `k3d image import <each image present locally> -c "$name"`. An application image that is not
   local stops the script (the leg tests the images the release built, it does not pull them).
7. **Models, with no download and no host path in a pod.** The script creates one read-only
   `PersistentVolume` with `hostPath: /ot-models` (a cluster object, so the chart's pods stay free
   of `hostPath`) and its claim; the values pass it as `engine.models.sharedExistingClaim`. The
   writable `models` claim is a fresh one from k3s's `local-path` class, and the script links the
   model sets into it the way a `--fresh` stack does (`engine_link_shared_models` in
   `scripts/lib/engine-overlay.sh`), through one `kubectl exec` in the engine pod's init phase.
   If the API's Hugging Face models cannot be served that way, K8S-3 adds the same read-only
   pattern for `huggingface` and reports it (check C3).
8. **Install.** `helm install ot <chart> -n ot --create-namespace -f ci/<leg>-values.yaml
   --wait --timeout 15m`. No `--rollback-on-failure`: the trap captures the failure first.
9. **Smoke.** `kubectl port-forward -n ot svc/frontend :8080` (kubectl picks the local port; the
   script reads it from the first output line, bounded by `timeout`). Log in as the initial
   admin, upload the file, wait for `completed` with the rehearsal's existing bounded wait helper
   (a status poll under `timeout`, not a fixed sleep), assert segments and at least one speaker,
   assert a search for a word of the transcript returns the file.
10. **`helm test ot -n ot`**, then `helm uninstall ot -n ot --wait`, then assert that
    `kubectl get all,pvc,configmap,secret -n ot -l app.kubernetes.io/instance=ot` is empty.

**`install-cpu.sh`** is the shared steps with `ci/cpu-values.yaml` and nothing else.

**`install-gpu.sh`** adds, before step 5:

- `OT_HELM_GPU_UUID` is required; there is no default, no index, no count, no `all`.
- Refuse when `nvidia-smi --query-compute-apps=gpu_uuid --format=csv,noheader` lists that UUID.
  The coordinator has reserved the card (host lock) before the script starts; the script does
  not take the lock itself.
- Build the node image once per run from `k3s-nvidia/Dockerfile`, tagged
  `ot-k3s-nvidia:<k3s tag>-<run id>` and removed by the trap. The Dockerfile is the k3d guide's,
  with three changes: the base and k3s tags of question 6; the device plugin at v0.17.1; the
  image rules of CTR-3 (pinned bases, no `latest`). It keeps the guide's
  `nvidia-ctk runtime configure --runtime=containerd` and the manifest copied to
  `/var/lib/rancher/k3s/server/manifests/`, with the `RuntimeClass` named `nvidia`.
- `extra=(--image "$node_image" --gpus "\"device=$OT_HELM_GPU_UUID\"")`.

and after step 5:

- `docker exec k3d-$name-server-0 nvidia-smi --query-gpu=uuid --format=csv,noheader` prints
  exactly one line and it equals the UUID; anything else stops the run.
- `kubectl wait node --all --for=jsonpath='{.status.allocatable.nvidia\.com/gpu}'=1
  --timeout=180s` (the device plugin's signal; the guide's known issue is a plugin that did not
  auto-deploy, which this turns into a bounded failure).
- During the smoke: the engine's `/healthz` (through `kubectl exec ... ot-engine healthcheck`)
  reports a GPU device and a lease; the host's
  `nvidia-smi --query-compute-apps=gpu_uuid,process_name` shows the engine on that UUID.

Both are one scenario (H) of `scripts/release/65-rehearse.sh`: CPU first, then GPU, back to back,
never two clusters at once.

## 9. Runs for the coordinator (once each; nothing here was run)

| Id | Decides | Recipe | Record |
|---|---|---|---|
| M1 | Question 5 | With the live stack stopped and GPU 1 not needed: `./opentr.sh start dev --cpu --fresh k8s1cpu --port-offset <free>`; upload the chosen AMI excerpt; time upload to `completed`; `./opentr.sh fresh-destroy k8s1cpu` | seconds, the file name; the bound = 3x |
| M2 | Question 7 on CI | One line in an existing workflow run: `sysctl -n vm.max_map_count` | the value; below 262144 means the CI install (if question 8 ever allows it) sets it with `sudo sysctl -w` in the workflow, not in a script |
| C1 | Row 2 | In the first CPU install: MinIO starts as 1000:1000 on a fresh claim | pass, or `runAsUser: 0` is refused and K8S-2 reports |
| C2 | Row 3 | In the first CPU install: the init script runs as 1000:999 (its `chown` to its own ids is a no-op) | pass; else the init container runs as root with `CHOWN`, `DAC_OVERRIDE`, `FOWNER` (allowed by the Baseline profile) and is the second stated exception |
| C3 | Section 8 step 7 | In the first CPU install: the API's reranker loads with no network fetch | pass, or the read-only `huggingface` claim is added |

## 10. Findings outside this item's paths (for a fix lane)

| Id | Path | Evidence | Fix |
|---|---|---|---|
| F1 | `frontend/nginx.conf`, `frontend/nginx-pki.conf` | `resolver 127.0.0.11 valid=10s;` is Docker's embedded DNS and does not exist in a pod; the variable upstreams (`$docs_upstream`, `$flower_upstream`, `$live_upstream`) are resolved per request by that resolver, and nginx's resolver does not apply the pod's search domains to a short name. On Kubernetes `/docs/`, `/flower/` and the live WebSocket `/engine/<name>/v1/live` answer 502. The literal upstreams (`backend`, `minio`) resolve at start and work | Make the config a template of the official image (`/etc/nginx/templates/*.template`, `envsubst`): `${OT_NGINX_RESOLVER}` (default `127.0.0.11`) and `${OT_UPSTREAM_SUFFIX}` (default empty; the chart sets `.<namespace>.svc.cluster.local`). Extend `test_nginx_upstreams_exist_in_every_mode.py`. Needed before K8S-2's frontend row is complete; the smoke (upload, complete, search) does not depend on it |
| F2 | `docs/design/repo-hardening/14-kubernetes-helm-chart.md` ("Measured", "Open question") | It still says `k3d` is not installed and asks the owner; v5.9.0 is installed (OQ1 closed) | The plan's owner updates both paragraphs |
| F3 | `14-kubernetes-helm-chart.md`, test leg step 2 | "`helm uninstall` leaves no resource and no volume" cannot hold with the defaults a data-keeping chart needs: uninstall never deletes `volumeClaimTemplates` claims | Reword to "with the `ci/` values"; section 3 gives the value |
| F4 | `14-kubernetes-helm-chart.md`, Tools | Step 1 runs Helm from the chart-testing image (Helm 3); the host has Helm 4, whose `--wait` default changed | State both versions in `tool-versions.env` (question 9) |
