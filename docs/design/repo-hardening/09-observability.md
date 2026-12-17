# 09 Observability

- Status: design only (the build is feature work for a later release)
- Requirements: R1, R6, R14 ([list](00-requirements.md))
- Depends on: 04, 06, 07, 10
- Work items: OBS-1 (OBS-2 to OBS-4 deferred)

Issue #1405. Decisions: [D2](00-structural-decisions.md) (the monitoring service set).

Sources: the OpenTelemetry docs for Python and Rust (<https://opentelemetry.io/docs/languages/python/>,
<https://opentelemetry.io/docs/languages/rust/>); the SDK environment variables
(<https://opentelemetry.io/docs/specs/otel/configuration/sdk-environment-variables/>); the Celery
instrumentation
(<https://opentelemetry-python-contrib.readthedocs.io/en/latest/instrumentation/celery/celery.html>);
the W3C Trace Context recommendation (<https://www.w3.org/TR/trace-context/>).

## Scope note

No requirement of this work asks for distributed tracing; R6 asks only for an observability
section in the docs. Tracing is new feature work. This plan therefore keeps one item, the design
note (OBS-1). OBS-2 to OBS-4 stay written below as the design's outline and are built in a later
release, once the maintainer confirms the scope. The observability docs page for this release
is the existing `operations/monitoring.md`, which describes what exists: metrics, dashboards and
alerts. AUD-6 (plan 13) brings it to the density standard. No tracing page is written until
OBS-4.

## Goal

Answer "why was this file slow?" or "where did this request fail?" from one trace that follows
the work across the API, Celery, the Rust engine and the database. The same instrumentation
serves a homelab and a scale-out deployment, and costs nothing when off.

## Measured

- Prometheus metrics exist: 12 backend modules import `prometheus_client`; `monitoring/` holds
  4 dashboards, one alert rule file and its rule tests (`scripts/check-prometheus-rules.sh`).
- There is no distributed tracing. No OpenTelemetry SDK in the backend or the engine. The
  backend has `opentelemetry-api` only as another library's dependency. The engine pins the
  `tracing` and `tracing-subscriber` crates for its logs, so the engine side is a bridge crate
  and an exporter, not new span code everywhere.
- The monitoring overlay has no `monitoring` profile today: its services start whenever the
  overlay is passed. Only the load exporters sit behind a profile.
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
| Trace store for the profile | Idle memory of each candidate in a container, one run by the coordinator | The one under 300 MB idle; if none, traces go to the collector's file exporter |
| Celery propagation | The instrumentation package's docs for the pinned Celery version | Use the package, or pass the header by hand in the one dispatch helper |
| Engine crates | docs.rs for the pinned `tracing` crate, the bridge crate and the OpenTelemetry crates | Exact versions for `[workspace.dependencies]`, compatible with the pinned `tracing` |
| Licences and advisories | Each candidate package against the licence gates and `scripts/dependency-audit.py`'s sources | Drop a candidate the gates would refuse |

One question cannot be answered by a design note: the overhead when tracing is on. It needs
the build, so it is OBS-4's acceptance test (wall time of one 10-minute file, on and off, three
runs each; on by default in the profile only if under 2%).

## Work items

OBS-1 runs in phase 4, after the BE and RS structure work items and JOB-2 have merged, so the
files it names are final.

### OBS-1 Design and package choice (R1)

- **Owns:** `docs/design/repo-hardening/inventory/observability.md`. Read-only otherwise: it
  adds no package and edits no code.
- **Steps:**
  1. Read the pages above, and the instrumentation pages for FastAPI, SQLAlchemy, Redis and
     httpx, for the versions `backend/requirements.txt` pins. Cite each.
  2. Name the trace-store candidates (at least two, plus the collector's file exporter) with
     image and tag. Hand the coordinator one script that starts each candidate alone with
     `docker run`, reads its idle memory after two minutes, and removes it. The coordinator runs
     it once.
  3. Answer the four questions of the table.
  4. Write the note: exact packages and versions for the backend and the engine; the span names
     and attributes (no transcript text, file name or user identifier in an attribute); where
     the context is injected and read, by file and symbol (the one Celery dispatch helper, the
     engine client, the engine's gRPC server); the setting names of the advanced tier; the
     files OBS-2, OBS-3 and OBS-4 each own, with no file in two lists.
- **Checks and guard:** n/a, read-only. The phase-4 review verifies it (XL-3 ran in phase 1).
- **Done:** OBS-2 and OBS-3 could start with no open choice; the only open number is the
  overhead, which is OBS-4's test.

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
- **Done:** the overhead is measured as the design table says, and the number is on the page.

## Depends on

Plan 07 (JOB-2), plans 06 and 10 (structure settled), plan 04 (compose layout, settings tiers).
