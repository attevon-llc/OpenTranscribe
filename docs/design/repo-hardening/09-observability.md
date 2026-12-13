# 09 Observability

## Goal
Answer "why was this file slow?" or "where did this request fail?" from one trace that follows the
work across the browser, API, Celery, the Rust engine and the database. Use the same instrumentation
for a homelab and for the cloud.

## Evidence
- Prometheus metrics exist in 39 files. There is no tracing: no OpenTelemetry in the backend or engine.
- Today, slow-job questions are answered by reading several logs by hand. The soak report rebuilds timing from DB rows.

## Approach
1. **Read the OpenTelemetry docs first.**
   - The Python SDK and its instrumentation packages for FastAPI, SQLAlchemy, Celery, Redis and httpx.
   - The Rust `tracing` + `opentelemetry` crates.
   - W3C trace-context propagation over gRPC metadata and Celery headers.
2. **Propagate one trace ID:**
   - from the API request into the Celery task headers;
   - from there into the engine gRPC metadata;
   - from there into the engine spans per stage (decode, VAD, ASR, diarization).
3. **Exporters.**
   - Off by default for homelab, so there is no extra container.
   - An optional `monitoring` profile with an OTel collector plus a small trace store; the detail plan picks it, for example Jaeger or Tempo.
   - The cloud deployment sends to its own backend.
4. **Logs carry the trace ID.** Structured JSON logs with `trace_id`, so logs and traces join.
5. **Guard:** a test that a request-to-engine trace has the expected spans.

## Lanes
- OBS-1: design and pick packages (read-only).
- OBS-2: backend instrumentation.
- OBS-3: engine spans and propagation.
- OBS-4: compose profile and docs.

## Done when
- One upload produces one trace with API, task, engine-stage and DB spans.
- It costs nothing when off; the measured overhead when on is recorded.

## Depends on
07 (the job layer settles first). It is needed before the cloud deployment work.
