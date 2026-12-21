# Chart changelog

All notable changes to the `opentranscribe` chart. The chart version follows SemVer; the
application version is `appVersion` in `Chart.yaml`.

## [Unreleased]

### Fixed

- The engine now becomes ready when its models come from `engine.models.sharedExistingClaim`. A new
  `link-models` init container (engine image, 1000:999, read-only root) links every provisioned set
  of that claim into the writable models claim the engine serves from, copies the provisioning
  marker and appends the licence record, as a `--fresh` compose stack does; nothing is copied. It
  fails, naming them, when a set of `engine.models.requiredSets` is missing or no set is verified.
  `engine.models.linkShared=false` turns it off.
- Every backend-image process (beat, internal-rpc, Flower and the download, cloud-asr, NLP and
  redaction workers) gets a 120 s startup budget, as the GPU and CPU workers already had. A compose
  `start_period` only delays the unhealthy mark, but a failed startup probe kills the container, so
  the old 20 to 60 s budgets could restart a slow boot in a loop.

### Security

- The API, migrate, workers, beat, internal-rpc, Flower, web server, docs, Postgres and Redis
  containers now run with a read-only root filesystem, with an `emptyDir` over each path they write
  (`/tmp`, `/app/temp`, the user cache, nginx's cache, run and rendered-config directories, the
  Postgres socket directory). Celery beat keeps its schedule file at `/tmp/celerybeat-schedule`.
  MinIO and OpenSearch stay writable (reasons in `deploy/helm/tests/trivy-ignore.rego`).

## [0.1.0]

### Added

- First version of the chart: the `standard` footprint of the compose chain as generic Kubernetes
  resources (four StatefulSets, the API, seven workers, beat, internal-rpc, engine, web server,
  Flower and docs), a values schema, a `scale` values file, two CI values files and `helm test` pods.
