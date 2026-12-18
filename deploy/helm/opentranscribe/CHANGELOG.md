# Chart changelog

All notable changes to the `opentranscribe` chart. The chart version follows SemVer; the
application version is `appVersion` in `Chart.yaml`.

## [Unreleased]

## [0.1.0]

### Added

- First version of the chart: the `standard` footprint of the compose chain as generic Kubernetes
  resources (four StatefulSets, the API, seven workers, beat, internal-rpc, engine, web server,
  Flower and docs), a values schema, a `scale` values file, two CI values files and `helm test` pods.
