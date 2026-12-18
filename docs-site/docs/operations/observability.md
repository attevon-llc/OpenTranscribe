---
title: Tracing
description: Follow one upload from the API through the worker and the engine, with the monitoring profile
---

OpenTranscribe can record one **trace** per request: the API call, the Celery task, the engine call, the engine's stages and the database statements, all under one trace ID. It is off by default and costs nothing while off.

## Turn it on

1. Set these in `.env`:

   ```bash
   COMPOSE_PROFILES=monitoring
   TRACING_ENABLED=true
   OTEL_EXPORTER_OTLP_ENDPOINT=http://otel-collector:4318
   ```

   `TRACING_ENABLED` is the only switch for the backend and workers. The engine exports whenever it is given an endpoint, so the endpoint line is also what turns the engine on.
2. Start the stack with the monitoring overlay: `./opentr.sh start dev --with-monitoring`.
3. Upload a file. Open Jaeger at `http://localhost:5194` (`JAEGER_PORT`), choose the service `opentranscribe-backend` and find the trace. Grafana (`http://localhost:5185`) shows slow jobs in the **Pipeline Stage Timing** dashboard, row **Traces**, and each row opens its trace.

## What runs

| Service | Image | Role |
|---|---|---|
| `otel-collector` | OpenTelemetry Collector `0.167.0` | One OTLP/HTTP endpoint (port 4318) for the three services; `memory_limiter` first, then `batch`, then export |
| `jaeger` | Jaeger v2 `2.23.0`, in-memory storage | Trace store and UI; traces are lost when it restarts |

Both sit behind the `monitoring` profile, so nothing starts unless the profile is on. Both images are pinned by digest. Nothing is sent outside your host: the collector forwards only to `jaeger` on the compose network, and the UI port is bound to `127.0.0.1`.

Spans never hold transcript text, file names, titles, emails, user or tenant IDs, query strings, headers or SQL parameters. File and job references are public UUIDs only.

## Settings

All are advanced settings in `.env`; the names are the standard OpenTelemetry variables.

| Name | Default | Used by |
|---|---|---|
| `TRACING_ENABLED` | `false` | Backend and workers (the engine follows its endpoint) |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | `http://otel-collector:4318` for the backend and workers, empty for the engine | All |
| `OTEL_EXPORTER_OTLP_PROTOCOL` | `http/protobuf` | All |
| `OTEL_EXPORTER_OTLP_HEADERS` | empty | All; a credential, never logged |
| `OTEL_RESOURCE_ATTRIBUTES` | empty | All |
| `OTEL_TRACES_SAMPLER`, `OTEL_TRACES_SAMPLER_ARG` | `parentbased_always_on` | Backend and workers |
| `OTEL_BSP_MAX_QUEUE_SIZE`, `OTEL_BSP_SCHEDULE_DELAY` | 2048, 5000 ms | All |
| `OTEL_PYTHON_FASTAPI_EXCLUDED_URLS` | `health,ready,metrics` | Backend |

## Send traces elsewhere

Point `OTEL_EXPORTER_OTLP_ENDPOINT` at any OTLP/HTTP receiver, or edit the `otlp/jaeger` exporter in `deploy/monitoring/otel-collector/config.yaml` to forward to your own backend and drop the `jaeger` service. Add credentials with `OTEL_EXPORTER_OTLP_HEADERS`.

## What it costs

- **Memory of the profile:** not measured yet. The idle footprint of the collector and Jaeger is measured by `observability-measure.sh` in the next test wave and will be recorded here.
- **Overhead on a job:** not measured yet. The target is under 2% of the wall time of a 10-minute file, tracing on against off; the number goes here when the test wave has run it.
- Spans are exported in batches by a background thread, with bounded queues, so a collector that is down cannot block a request or a job.
