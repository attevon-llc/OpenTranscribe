---
title: "Engine standard APIs"
description: "Engine standard APIs"
---

Part of [Engine](../operations/engine-preview.md).

## Standard APIs

Besides its own contract (`engine/proto/ot_engine/v1/engine.proto`), the engine speaks the
industry-standard APIs, so standard clients, Kubernetes and Prometheus use it unchanged:

| API | Where | Specification |
|---|---|---|
| Kubernetes probes | `GET /startupz` (startupProbe), `/healthz` (livenessProbe), `/readyz` (readinessProbe) | [Configure liveness, readiness and startup probes](https://kubernetes.io/docs/tasks/configure-pod-container/configure-liveness-readiness-startup-probes/) |
| Open Inference Protocol v2, REST | `GET /v2`, `/v2/health/live`, `/v2/health/ready`, `GET /v2/models/{name}[/versions/{v}]`, `.../ready`, `POST .../infer` | [KServe `required_api.md`](https://github.com/kserve/kserve/blob/master/docs/predict-api/v2/required_api.md) |
| Open Inference Protocol v2, gRPC | `inference.GRPCInferenceService` on the gRPC port | [`grpc_predict_v2.proto`](https://github.com/kserve/kserve/blob/master/docs/predict-api/v2/grpc_predict_v2.proto) (vendored in `engine/proto/kserve/`) |
| OpenAI transcriptions | `POST /v1/audio/transcriptions` | [Create transcription](https://platform.openai.com/docs/api-reference/audio/createTranscription) |
| OpenAI embeddings | `POST /v1/embeddings` (and TEI's `GET /info`) | [Create embeddings](https://platform.openai.com/docs/api-reference/embeddings/create) |
| OpenAI models | `GET /v1/models`, `GET /v1/models/{model}` | [Models](https://platform.openai.com/docs/api-reference/models) |
| Prometheus | `GET /metrics` | [Exposition formats](https://prometheus.io/docs/instrumenting/exposition_formats/), [metric naming](https://prometheus.io/docs/practices/naming/) |

The probes, `/metrics`, `/v2` and `/v2/health/*` are open (nothing worth protecting, internal
network only). Every other route, and every gRPC service, takes the internal secret as
`Authorization: Bearer <secret>`. Every route reads the admission class from `x-ot-priority`
(`interactive`, the default, `bulk` or `backfill`); a full queue is 429 with `Retry-After`
(`RESOURCE_EXHAUSTED` with a `RetryInfo` on gRPC).

A pod spec for the engine's three probes (a pod whose models are missing finishes starting, so it
is kept out of service by readiness instead of being restarted in a loop):

```yaml
startupProbe:
  httpGet: { path: /startupz, port: 8710 }
  periodSeconds: 5
  failureThreshold: 60   # up to 5 minutes to load the models
livenessProbe:
  httpGet: { path: /healthz, port: 8710 }
  periodSeconds: 15
readinessProbe:
  httpGet: { path: /readyz, port: 8710 }
  periodSeconds: 5
```

**Open Inference Protocol models.** Each embedder the engine serves is a model named by its model
id (the name `/v1/embeddings` takes; a `/` in it may be sent raw or as `%2F`), versioned by its
pinned revision: input `text` (`BYTES`, one text per element), output `embedding` (`FP32`,
`[n, dimension]`). gRPC requests may use typed contents or raw contents (little-endian; a raw
`BYTES` element is a 4-byte little-endian length and the bytes).

**OpenAI transcriptions.** The uploaded file is streamed to `openai.upload_dir` (unset: `uploads` under `scratch.spool_dir`; a 0600 file
inside the `engine_spool` volume, removed when the request ends) and refused with 413 above
`openai.max_upload_bytes` (1 GiB). `model` is a model the engine serves or `whisper-1` for its
default; `response_format` is `json`, `text`, `srt`, `verbose_json`, `vtt` or `diarized_json`;
`diarize=true` (an extension) adds speakers to `verbose_json`. Point the `openai_compatible` ASR
provider at `http://ot-engine:8710/v1` with the engine secret as its key.
