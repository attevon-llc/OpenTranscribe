# 09 Observability

- Status: design only (the build is feature work for a later release)
- Requirements: R1, R6, R14 ([list](00-requirements.md))
- Depends on: 04, 06, 07, 10
- Work items: OBS-1 (OBS-2 to OBS-4 deferred)

Issue #1405. Decisions: [D2](00-structural-decisions.md) (the monitoring service set).

Sources: the OpenTelemetry docs (<https://opentelemetry.io/docs/>); the W3C Trace Context recommendation
(<https://www.w3.org/TR/trace-context/>).

## Scope note

No requirement of this work asks for distributed tracing; R6 asks only for an observability
section in the docs. Tracing is new feature work. This plan therefore keeps one item, the design
note (OBS-1). OBS-2 to OBS-4 stay written below as the design's outline and are built in a later
release, once the maintainer confirms the scope. The observability docs page for this release
describes what exists: metrics, dashboards and alerts (AUD-6).

## Goal

Answer "why was this file slow?" or "where did this request fail?" from one trace that follows
the work across the API, Celery, the Rust engine and the database. The same instrumentation
serves a homelab and a scale-out deployment, and costs nothing when off.

## Measured

- Prometheus metrics exist: 13 backend modules, 4 dashboards, alert rules with tests under
  `monitoring/`.
- There is no tracing. No OpenTelemetry SDK in the backend or the engine (the API package is
  present only as another library's dependency).
- A slow job is diagnosed today by reading several logs; the soak report rebuilds timings from
  database rows.

## Design

- One trace id from the API request, into the Celery task headers, into the engine's gRPC
  metadata, into one span per engine stage (decode, VAD, ASR, diarization, assembly). W3C trace
  context throughout.
- Logs are structured and carry `trace_id`, so logs and traces join.
- **Off by default.** No exporter, no extra container. The SDK is set up when a process starts,
  so tracing is switched on by an environment setting of the advanced tier (D5), not by an admin
  setting, together with the `monitoring` profile, which adds a collector and a small trace store.
- A scale-out or cloud deployment points the exporter at its own backend with standard
  `OTEL_*` variables (advanced tier, D5).

**Bounded deep-dive (OBS-1), with what decides each choice:**

| Question | Measure or read | Decides |
|---|---|---|
| Trace store for the profile | Idle memory of each candidate in a container | The one under 300 MB idle; if none, traces go to the collector's file exporter |
| Overhead when on | Wall time of one 10-minute file, tracing on and off, three runs each | Ship on-by-default in the profile only if under 2% |
| Celery propagation | The instrumentation package's docs for the pinned Celery version | Use the package, or pass the header by hand in the one dispatch helper |
| Engine crates | docs.rs for the pinned `tracing` and OpenTelemetry crates | Exact versions for `[workspace.dependencies]` |

## Work items

All in phase 4, after BE and RS structure work items and JOB-2 have merged.

### OBS-1 Design and package choice (R1)

- **Owns:** `inventory/observability.md`.
- **Steps:** read the OpenTelemetry docs for the Python SDK and the FastAPI, SQLAlchemy, Celery,
  Redis and httpx instrumentations, and for the Rust crates; answer the four questions above
  (the maintainer supplies the two measurements); list exact packages and versions, the span
  names, and the files each later work item touches.
- **Checks and guard:** n/a, read-only; verified by XL-3.
- **Done:** OBS-2 and OBS-3 could start with no open choice.

### OBS-2 Backend (deferred)

- **Owns:** a new `backend/app/core/tracing.py`, the app factory and Celery set-up lines that
  call it, the logging configuration, `backend/requirements.txt` lines.
- **Steps:** set up the SDK only when the setting is on; instrument with the documented packages,
  no hand-written spans where a package exists; inject the context into task headers in the one
  dispatch path and into gRPC metadata in the engine client; add `trace_id` to log records.
- **Checks:** unit tests with an in-memory exporter: a request produces API, task and client
  spans with one trace id; with the setting off, no SDK object is created.
- **Guard:** those tests.
- **Done:** one trace id from request to engine call.

### OBS-3 Engine (deferred)

- **Owns:** span code in `engine/crates/ot-engine-server` and `ot-engine-core`; the workspace
  dependency lines.
- **Steps:** read the trace context from gRPC metadata; one span per stage; export only when
  configured; no new unbounded channel.
- **Checks:** `cargo test -p` for the two crates with an in-memory exporter; clippy; the layering
  test (no tracing exporter in core crates).
- **Guard:** a test that a job request with a trace header yields the stage spans under it.
- **Done:** engine spans appear under the request's trace.

### OBS-4 Profile, dashboards, docs (deferred)

- **Owns:** the monitoring service set under `deploy/compose/services/`, `deploy/monitoring/**`,
  the docs page `operations/observability.md`.
- **Steps:** add the collector and the chosen store to the monitoring set; one dashboard panel
  linking a slow job to its trace; write the page (how to turn it on, what it costs, how to send
  elsewhere).
- **Checks:** golden config test for the monitoring chain; alert rule tests.
- **Guard:** an e2e test in the full test run: one upload produces one trace with API, task, engine-stage
  and database spans.
- **Done:** the measured overhead is on the page.

## Depends on

Plan 07 (JOB-2), plans 06 and 10 (structure settled), plan 04 (compose layout, settings tiers).
