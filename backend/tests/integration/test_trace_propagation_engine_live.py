"""One upload, one trace: the request's ``traceparent`` reaches the engine's job span (OBS-4).

Opt-in (``opt_in_gate``): the release gate's shard stacks do not start the monitoring profile, and
tracing is off by default, so there is no Jaeger to ask and the test would fail on every shard.
Run it by hand against a stack started with ``./opentr.sh start dev --with-monitoring`` and
``TRACING_ENABLED=true`` (the collector and Jaeger services of
``deploy/compose/services/docker-compose.monitoring.yml``; ``JAEGER_PORT`` names Jaeger's published
port, which ``--fresh`` does not offset), with ``-m 'integration and opt_in_gate'``. The
test sends one upload carrying a W3C ``traceparent`` it made up, waits for the file to finish
(the pipeline calls the engine from a Celery worker), then asks Jaeger's query API for that trace
id and checks both ends of the chain are in it:

* a span of the backend side (API, worker or engine client) and a span of the engine service;
* the engine's ``job`` span has a parent, and that parent is a span of the same trace that
  another service produced: the context crossed the gRPC call, it did not start a new trace;
* a control trace id nobody sent has no spans at all, so a stack that exports every span under
  one fixed id cannot pass.

Dropping the ``traceparent`` before the engine call (``engine_metadata`` returning ``[]``) makes
the engine's job span a root of its own trace, so the engine service is absent from the trace
queried here and the test fails.

Docs read: Jaeger query API ``GET /api/traces/{trace_id}`` (https://www.jaegertracing.io/docs/2.23/apis/)
and W3C Trace Context (https://www.w3.org/TR/trace-context/).
"""

from __future__ import annotations

import os
import secrets
import time
import uuid
from pathlib import Path
from typing import Any

import pytest
import requests

from tests.fixtures.stack_preflight import stack_port

pytestmark = [pytest.mark.integration, pytest.mark.opt_in_gate]

SAMPLE_WAV = Path(__file__).resolve().parents[1] / "fixtures" / "media" / "sample_short.wav"
ADMIN_EMAIL = "admin@example.com"
ADMIN_PASSWORD = os.environ.get("OT_TEST_ADMIN_PASSWORD", "password")

BACKEND_SERVICES = {"opentranscribe-backend", "opentranscribe-worker"}
ENGINE_SERVICE = "opentranscribe-engine"
#: The pipeline plus the exporters' two batch delays (SDK 5 s, collector 5 s).
FILE_COMPLETE_TIMEOUT_S = 600
TRACE_VISIBLE_TIMEOUT_S = 90
TERMINAL_FAILURES = {"error", "failed", "cancelled"}


def _jaeger_url() -> str:
    port = os.environ.get("JAEGER_PORT", "5194")
    return f"http://127.0.0.1:{port}"


def _backend_url() -> str:
    return f"http://localhost:{stack_port('BACKEND_PORT')}"


def _fetch_trace(trace_id: str) -> list[dict[str, Any]]:
    """The spans Jaeger holds for ``trace_id``, each tagged with its service name."""
    try:
        resp = requests.get(f"{_jaeger_url()}/api/traces/{trace_id}", timeout=15)
    except requests.RequestException as exc:
        pytest.fail(
            "Jaeger is not reachable: start the stack with the monitoring profile and "
            f"TRACING_ENABLED=true (JAEGER_PORT={os.environ.get('JAEGER_PORT', '5194')}): {exc}"
        )
    if resp.status_code == 404:
        return []
    assert resp.status_code == 200, f"Jaeger answered {resp.status_code}"
    spans: list[dict[str, Any]] = []
    for trace in resp.json().get("data") or []:
        processes = trace.get("processes", {})
        for span in trace.get("spans", []):
            service = processes.get(span.get("processID"), {}).get("serviceName", "")
            spans.append({**span, "service": service})
    return spans


def _wait_for_engine_span(trace_id: str) -> list[dict[str, Any]]:
    deadline = time.monotonic() + TRACE_VISIBLE_TIMEOUT_S
    spans: list[dict[str, Any]] = []
    while time.monotonic() < deadline:
        spans = _fetch_trace(trace_id)
        if any(s["service"] == ENGINE_SERVICE for s in spans):
            return spans
        time.sleep(3)
    return spans


def _admin_session() -> requests.Session:
    session = requests.Session()
    resp = session.post(
        f"{_backend_url()}/api/auth/token",
        data={"username": ADMIN_EMAIL, "password": ADMIN_PASSWORD},
        timeout=30,
    )
    assert resp.status_code == 200, f"admin login failed: {resp.status_code}"
    csrf = session.cookies.get("csrf_token")
    assert csrf, "login set no csrf_token cookie"
    session.headers["X-CSRF-Token"] = csrf
    return session


def _wait_until_processed(session: requests.Session, file_uuid: str) -> str:
    deadline = time.monotonic() + FILE_COMPLETE_TIMEOUT_S
    status = "unknown"
    while time.monotonic() < deadline:
        resp = session.get(f"{_backend_url()}/api/files/{file_uuid}", timeout=30)
        status = str(resp.json().get("status", "unknown")) if resp.status_code == 200 else "unknown"
        if status == "completed" or status in TERMINAL_FAILURES:
            return status
        time.sleep(3)
    return status


def _remove_file(session: requests.Session, file_uuid: str) -> None:
    """Delete, then destroy, the file this test uploaded (the only data it owns)."""
    base = f"{_backend_url()}/api/files/{file_uuid}"
    for method, url in (("delete", base), ("delete", f"{base}/purge")):
        try:
            getattr(session, method)(url, timeout=30)
        except requests.RequestException:
            continue


def test_the_upload_traceparent_reaches_the_engine_job_span() -> None:
    trace_id = secrets.token_hex(16)
    traceparent = f"00-{trace_id}-{secrets.token_hex(8)}-01"
    session = _admin_session()

    name = f"obs4-trace-{uuid.uuid4().hex[:8]}.wav"
    with SAMPLE_WAV.open("rb") as fh:
        upload = session.post(
            f"{_backend_url()}/api/files",
            files={"file": (name, fh, "audio/wav")},
            headers={"traceparent": traceparent},
            timeout=120,
        )
    assert upload.status_code == 200, f"upload failed: {upload.status_code} {upload.text[:200]}"
    file_uuid = str(upload.json()["uuid"])

    try:
        status = _wait_until_processed(session, file_uuid)
        assert status == "completed", f"the file ended as {status}, so no engine call to trace"
        spans = _wait_for_engine_span(trace_id)
    finally:
        _remove_file(session, file_uuid)

    services = {s["service"] for s in spans}
    assert services & BACKEND_SERVICES, f"no backend-side span under {trace_id}: {sorted(services)}"
    assert ENGINE_SERVICE in services, (
        f"the engine produced no span in trace {trace_id}: the traceparent did not reach it "
        f"(services seen: {sorted(services)})"
    )

    by_id = {s["spanID"]: s for s in spans}
    jobs = [s for s in spans if s["service"] == ENGINE_SERVICE and s["operationName"] == "job"]
    assert jobs, f"no engine job span; engine spans: {[s['operationName'] for s in spans]}"
    for job in jobs:
        parents = [r["spanID"] for r in job.get("references", []) if r.get("refType") == "CHILD_OF"]
        assert parents, "the engine job span is a root: it did not join the caller's trace"
        parent = by_id.get(parents[0])
        assert parent is not None, f"the job span's parent {parents[0]} is not in the trace"
        assert parent["service"] in BACKEND_SERVICES, (
            f"the job span's parent belongs to {parent['service']}, not to the caller"
        )


def test_a_trace_id_nobody_sent_has_no_spans() -> None:
    assert _fetch_trace(secrets.token_hex(16)) == []
