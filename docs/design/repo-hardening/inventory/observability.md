# Observability: tracing design and package choice (OBS-1, R1)

Written 2026-12-17 on `4bfd587b0` (`hardening/phase-2`). Design only (decision O15): no package
added, no code changed. OBS-2 to OBS-4 are built in a later release from this note. Paths are
today's; the move tool rewrites them. Plan: [09-observability.md](../09-observability.md).

One number is open: the idle memory of the trace store. The coordinator measures it once with
[`observability-measure.sh`](observability-measure.sh) (not run by this lane); section 5 gives
the rule that turns the result into the choice. The overhead with tracing on is OBS-4's test.

## 1. Pages read

| Page | Used for |
|---|---|
| <https://opentelemetry.io/docs/specs/otel/configuration/sdk-environment-variables/> | Setting names and defaults (section 6) |
| <https://opentelemetry.io/docs/languages/python/propagation/> | Inject and extract with `TraceContextTextMapPropagator` |
| <https://opentelemetry-python-contrib.readthedocs.io/en/latest/instrumentation/celery/celery.html> | Set-up in `worker_process_init`; `use_span_links` |
| <https://opentelemetry-python-contrib.readthedocs.io/en/latest/instrumentation/fastapi/fastapi.html> | `instrument_app`, excluded URLs, header capture is opt-in |
| <https://opentelemetry-python-contrib.readthedocs.io/en/latest/instrumentation/sqlalchemy/sqlalchemy.html> | `instrument(engine=...)`; the commenter is opt-in |
| <https://opentelemetry-python-contrib.readthedocs.io/en/latest/instrumentation/redis/redis.html> | Global or per-client; the hook sees every command argument |
| <https://opentelemetry-python-contrib.readthedocs.io/en/latest/instrumentation/httpx/httpx.html> | `HTTPXClientInstrumentor`, `HTTPX2ClientInstrumentor`, excluded URLs |
| <https://opentelemetry-python-contrib.readthedocs.io/en/latest/instrumentation/grpc/grpc.html> | Client interceptor; rejected, section 3 |
| <https://opentelemetry-python-contrib.readthedocs.io/en/latest/instrumentation/logging/logging.html> | Field names; rejected, section 3 |
| <https://docs.rs/tracing-opentelemetry/0.34.0/tracing_opentelemetry/> | The bridge layer, `otel.*` fields, `OpenTelemetrySpanExt` |
| <https://docs.rs/opentelemetry-otlp/0.33.1/opentelemetry_otlp/> | Exporter features, transport and runtime rule |
| <https://www.jaegertracing.io/docs/2.23/getting-started/>, <https://www.jaegertracing.io/docs/2.23/storage/memory/> | All-in-one, in-memory store, `max_traces` |
| <https://docs.victoriametrics.com/victoriatraces/> | Port 10428, `-storageDataPath`, `-retentionPeriod` (7 days) |
| <https://github.com/open-telemetry/opentelemetry-collector-contrib/blob/v0.167.0/exporter/fileexporter/README.md> | File exporter: in the core image, alpha, rotation keys |

Version, licence and requirement facts come from the registries on 2026-12-17: the PyPI JSON
API, the crates.io API, Docker Hub tags, the GitHub licence field. Advisories: the OSV API
(`api.osv.dev/v1/querybatch`) returned none for all 20 packages of sections 2 and 4 at these
versions. `scripts/dependency-audit.py` (pip-audit, `cargo deny check advisories`) is the gate
and runs when OBS-2 and OBS-3 add the lines.

## 2. Backend packages

`opentelemetry-api==1.45.2` is already pinned (`backend/requirements.txt:272`, through
`google-api-core`). The SDK pins its API exactly, so the set is the 1.45.2 / 0.66b2 release
pair; no existing pin moves. All are Apache-2.0, `requires_python >=3.10`, not yanked.

| Package | Version | Requirement checked against today's pin |
|---|---|---|
| `opentelemetry-sdk` | 1.45.2 | `opentelemetry-api==1.45.2` |
| `opentelemetry-semantic-conventions` | 0.66b2 | pinned by the SDK |
| `opentelemetry-exporter-otlp-proto-http` | 1.45.2 | `requests~=2.7` (2.34.2), `googleapis-common-protos~=1.52` (1.76.0) |
| `opentelemetry-exporter-otlp-proto-common`, `opentelemetry-proto` | 1.45.2 | `protobuf<8.0,>=5.0` (7.36.2) |
| `opentelemetry-exporter-otlp-common`, `opentelemetry-exporter-http-transport` | 0.66b2 | required by the HTTP exporter |
| `opentelemetry-instrumentation`, `opentelemetry-util-http` | 0.66b2 | `wrapt<3.0.0,>=1.0.0` (2.5.2), `packaging>=18.0` (26.4) |
| `opentelemetry-instrumentation-fastapi`, `-asgi` | 0.66b2 | `fastapi~=0.92` (0.136.3) |
| `opentelemetry-instrumentation-celery` | 0.66b2 | `celery<6.0,>=4.0` (5.7.0) |
| `opentelemetry-instrumentation-sqlalchemy` | 0.66b2 | `sqlalchemy<2.1.0,>=1.0.0` (2.0.58) |
| `opentelemetry-instrumentation-httpx` | 0.66b2 | `httpx>=0.18.0` (0.28.1), `httpx2>=2.0.0` (2.16.2) |

The lines go into `requirements.txt`, `requirements-lite.txt` and `requirements-ci.txt` alike.

## 3. Backend decisions

| Question | Decision | Why |
|---|---|---|
| Transport | OTLP over HTTP with protobuf, port 4318, in the backend and the engine | No gRPC exporter thread inside forked Celery children; the engine docs name the blocking HTTP client as the one for the default batch processor |
| Celery propagation (table row 2) | Use the package. `CeleryInstrumentor().instrument()` in the API process and in each worker | It connects its own `before_task_publish` and `task_prerun` receivers, so every `apply_async`, `delay` and `send_task` is covered. There is no single dispatch helper: 134 files under `backend/app` publish tasks |
| Where the worker sets up | `init_worker_process` (`worker_process_init`, prefork) and a `worker_init` receiver for the `threads` pool, both in `backend/app/core/celery_worker_lifecycle.py` | The Celery page: tracing must start after the worker process starts, for the batch processor's thread. The gpu, redaction and gpu-scale workers default to `--pool=threads` (`docker-compose.yml:591,814`), where `worker_process_init` never fires |
| `request_id` header | Kept (`inject_request_id_header`, `adopt_request_id`, `backend/app/core/celery.py:395,429`) | It is the audit id; the trace id is added beside it, not instead |
| Engine gRPC | Inject by hand in `EngineClient._metadata` (`backend/app/engine_client/client.py:236`) with `opentelemetry.propagate.inject`, and in `admin_status.py:48`; one hand-written CLIENT span per engine call in the client | The package's channel interceptor wraps the returned call object, and the client calls `.cancel()` on it (`client.py:148`, `stream.py:79,83`). Its page shows unary calls only. Every call already passes through `_metadata` |
| Database | `SQLAlchemyInstrumentor().instrument(engine=engine)` for the engine of `backend/app/db/base.py:29`; commenter off | Migration and probe engines are not traced |
| Redis | Not instrumented | `RedisInstrumentor().instrument()` patches every client, including the broker's poll loop; the hook receives raw keys and values. Queue wait is already a metric and shows as the gap between the publish and run spans |
| Outbound HTTP | `HTTPXClientInstrumentor` and `HTTPX2ClientInstrumentor`, global | LLM and provider calls explain slow jobs. Header capture stays off (opt-in by env) |
| FastAPI | `FastAPIInstrumentor.instrument_app(app, excluded_urls=...)` after the last `add_middleware` (`backend/app/main.py:385`) | Health, metrics and static paths are excluded |
| Logs | A `TraceIdFilter` beside `RequestIdFilter` (`backend/app/core/logging_config.py:46`) sets `trace_id` from the current span, `-` when none | The logging package names the field `otelTraceID` and its format option calls `logging.basicConfig`, which this module owns |
| Off | No SDK import, no provider, no instrumentor call when the setting is off | The API package alone is a no-op |

Redis and SQL text are the two places a value could leak. OBS-2's guard test sends a request
whose file name, user email, transcript text and query-string token are sentinels, and fails if
any exported attribute value contains one.

## 4. Engine crates

Pinned today: `tracing =0.1.44`, `tracing-subscriber =0.3.23`, `tonic =0.14.9`, `prost =0.14.6`,
`reqwest =0.13.5`, toolchain 1.97.1 (`engine/Cargo.toml:65-146`, `engine/rust-toolchain.toml`).

| Crate | Version | Licence | Requirement checked |
|---|---|---|---|
| `tracing-opentelemetry` | =0.34.0 | MIT | `tracing ^0.1.35`, `tracing-subscriber ^0.3.22` (`registry`), `opentelemetry ^0.33.0` |
| `opentelemetry` | =0.33.1 | Apache-2.0 | feature `trace` only |
| `opentelemetry_sdk` | =0.33.1 | Apache-2.0 | feature `trace` only; `rand ^0.9` (0.9.5 is in the lock) |
| `opentelemetry-otlp` | =0.33.1 | Apache-2.0 | features `trace`, `http-proto`, `reqwest-blocking-client`; `reqwest ^0.13.1`, `prost ^0.14` |
| `opentelemetry-http`, `opentelemetry-proto` | 0.33.1 | Apache-2.0 | pulled by the exporter |

- All declare `rust-version` 1.75. MIT and Apache-2.0 are in `engine/deny.toml`'s allow list.
- `default-features = false` on each: the defaults add metrics, logs and internal logs.
- The exporter's page: the default batch processor exports on its own thread, so OTLP over HTTP
  uses the blocking reqwest client; do not pair it with an async client. This adds `blocking`
  to reqwest's features and no second HTTP stack. The gRPC exporter would also fit the pinned
  tonic (`^0.14.1`) but needs a Tokio runtime held for it.
- `tracing-opentelemetry`'s page says breaking changes still occur: the four are bumped together.
- Exporter crates are dependencies of `ot-engine-server` only. `ot-engine-core` has no `tracing`
  dependency today and gets the facade alone (`tracing.workspace = true`).

**Where the context is read and carried.**

- Read: `JobsService::submit` (`engine/crates/ot-engine-server/src/grpc/jobs.rs:87`), from
  `request.metadata()` before `into_inner()`, through an `Extractor` over `MetadataMap` and the
  global propagator; `OpenTelemetrySpanExt::set_parent` on the job span. The same in the media
  services (`grpc/media.rs`, `grpc/text.rs`) and the live session start.
- Carried: a `span: tracing::Span` field on `JobCtx` (`ot-engine-core/src/job.rs:199`). Each
  stage runs under `info_span!(parent: &ctx.span, ...)` with `Instrument` for futures and
  `in_scope` on blocking threads. No new channel.
- Installed: `logging::init` (`ot-engine-server/src/logging.rs:10`, called at
  `engine_cli.rs:139`) becomes a registry with the fmt layer and an optional OpenTelemetry
  layer (`Option<Layer>` is a layer; `None` when off). `EnvFilter` moves onto the fmt layer, so
  `RUST_LOG=warn` does not drop spans; the OpenTelemetry layer takes spans of `ot_engine*`
  targets only.
- Logs: the job span records a `trace_id` field, which the JSON formatter prints with the span.
- Sampling: parent-based in code. The engine follows the caller's decision.

## 5. Trace store (table row 1)

| Order | Candidate | Image | Licence | Notes |
|---|---|---|---|---|
| 1 | Jaeger v2, in-memory store | `jaegertracing/jaeger:2.23.0` | Apache-2.0 | Own UI (16686), OTLP on 4318, `max_traces` bounds memory; traces are lost on restart |
| 2 | VictoriaTraces | `victoriametrics/victoria-traces:v0.13.0` | Apache-2.0 | Disk store, 7-day retention, Jaeger query API for Grafana; version 0.x |
| 3 | Tempo | `grafana/tempo:2.10.11` | AGPL-3.0 | A separate container, like Grafana in the overlay today; needs Grafana to read |
| fallback | Collector file exporter | `otel/opentelemetry-collector:0.167.0` | Apache-2.0 | In the core image; alpha; JSON files, rotated |

Digests are in the script. **Rule:** the first candidate in this order that stays up and reads
under 300 MB idle is the store. If none does, traces go to the collector's file exporter. The
collector runs in every case (one OTLP endpoint for the three services, a memory limiter, the
place a cloud deployment re-points), so its own row is part of the profile's cost.

The script starts each candidate alone (`--network none`, 1 GB cap, no port, no volume), waits
120 s, reads `docker stats` once, removes it, and prints a TSV. A candidate that exits is
reported `not-measured` and the script exits 1.

## 6. Settings (advanced tier, D5 class d)

| Name | Default | Read by |
|---|---|---|
| `TRACING_ENABLED` | `false` | Backend, workers, engine. The only switch. `OTEL_SDK_DISABLED` is not it: its default is enabled |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | `http://otel-collector:4318` in the monitoring set | All three |
| `OTEL_EXPORTER_OTLP_PROTOCOL` | `http/protobuf` | All three |
| `OTEL_EXPORTER_OTLP_HEADERS` | empty | All three; a credential, so never logged |
| `OTEL_SERVICE_NAME` | `opentranscribe-backend`, `-worker`, `-engine`, set per service in compose | Each |
| `OTEL_RESOURCE_ATTRIBUTES` | empty | All three |
| `OTEL_TRACES_SAMPLER`, `OTEL_TRACES_SAMPLER_ARG` | `parentbased_always_on` | Backend and workers; the engine follows the parent |
| `OTEL_BSP_MAX_QUEUE_SIZE`, `OTEL_BSP_SCHEDULE_DELAY` | 2048, 5000 ms (the spec's) | All three |
| `OTEL_PYTHON_FASTAPI_EXCLUDED_URLS` | health, ready, metrics | Backend |

`OTEL_PROPAGATORS` is left at the spec default (`tracecontext,baggage`); baggage is never set.

## 7. Spans and attributes

No attribute holds transcript text, a file name, a title, an email, a user or tenant id, a URL
query string, a header value or a SQL parameter. Ids are the public UUIDs only.

| Span | Kind | From | Attributes |
|---|---|---|---|
| `{method} {route}` | SERVER | FastAPI package | the HTTP conventions; route template, never the raw path |
| `apply_async/{task}` | PRODUCER | Celery package | the messaging conventions, task name, queue |
| `run/{task}` | CONSUMER | Celery package | the same, plus retries and state |
| SQL statement | CLIENT | SQLAlchemy package | the database conventions; statement with placeholders |
| `{method}` | CLIENT | httpx package | the HTTP conventions; host and path, no query |
| `engine.{rpc}` (`engine.Submit`, `engine.Redact`, ...) | CLIENT | hand-written, engine client | `rpc.system=grpc`, `rpc.service`, `rpc.method`, `rpc.grpc.status_code`, `ot.engine.name` |
| `engine.job` | SERVER | engine | `ot.job.id`, `ot.file.ref` (UUID), `ot.job.class`, `ot.engine.gpu_index`, `otel.status_code` |
| `engine.stage.{name}`: `queue`, `fetch`, `decode`, `vad`, `asr`, `align`, `diarization`, `embed`, `assemble`, `redact` | INTERNAL | engine, one per `StageName` (`ot-engine-core/src/stage.rs:10`) | `ot.stage`, `ot.audio.seconds`, `ot.asr.model` (asr only), `ot.windows` (vad, asr) |

## 8. Files each later item owns

No file is in two lists.

- **OBS-2:** new `backend/app/core/tracing.py`; the call lines in `backend/app/main.py`,
  `backend/app/core/celery.py` and `backend/app/core/celery_worker_lifecycle.py`;
  `backend/app/core/logging_config.py`; `backend/app/db/base.py` (one call);
  `backend/app/engine_client/client.py` and `admin_status.py`; the setting in
  `backend/app/core/config.py`; `backend/requirements.txt`, `-lite.txt`, `-ci.txt`; new tests
  in the domain package of `backend/tests/unit/` that holds the core tests after TST-8.
- **OBS-3:** `engine/Cargo.toml` (workspace lines), `engine/Cargo.lock`;
  `engine/crates/ot-engine-server/` (`Cargo.toml`, `src/logging.rs`, `src/engine_cli.rs`, a new
  `src/trace_context.rs`, the `src/grpc/` handlers); `engine/crates/ot-engine-core/`
  (`Cargo.toml`, `src/job.rs`, the stage runner); `engine/deny.toml` only if a gate asks.
- **OBS-4:** `docker-compose.monitoring.yml` (the collector, the store, a `monitoring` profile)
  and the three services' `environment` lines for the names of section 6; new
  `monitoring/otel-collector/config.yaml`; `monitoring/grafana/**` (data source, panel);
  `.env.example` and the generated settings reference; `docs-site/docs/operations/observability.md`;
  the golden config test and the e2e trace test.

## 9. Checked by the builds, not by this note

- That the SQLAlchemy and httpx spans carry no bound value or query string at 0.66b2: their
  pages do not say. OBS-2's sentinel test decides; a hit is fixed with the package's hook or by
  dropping that instrumentor.
- That `cargo deny check` passes with the six crates in the lock (duplicate versions, bans).
- The overhead with tracing on (OBS-4, under 2% to be on by default in the profile).
