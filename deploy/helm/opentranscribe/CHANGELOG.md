# Chart changelog

All notable changes to the `opentranscribe` chart. The chart version follows SemVer; the
application version is `appVersion` in `Chart.yaml`.

## [Unreleased]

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
