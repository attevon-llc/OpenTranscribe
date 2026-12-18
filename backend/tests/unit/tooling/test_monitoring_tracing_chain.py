"""The monitoring chain carries the trace path: collector, store, one switch (OBS-4).

Read as text, no Docker CLI needed. What it proves that the compose golden file does not: the
two tracing services sit behind the ``monitoring`` profile and are pinned by digest, the collector
config is the documented pipeline (OTLP in, ``memory_limiter`` first and ``batch`` last, OTLP out
to the store), and the services only name the ``OTEL_*`` variables of the design note.

Docs read: OpenTelemetry Collector configuration and the memory_limiter and batch processor READMEs
(https://opentelemetry.io/docs/collector/configuration/), Jaeger v2 getting started
(https://www.jaegertracing.io/docs/2.23/getting-started/).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[4]
OVERLAY = REPO_ROOT / "deploy/compose/services/docker-compose.monitoring.yml"
COLLECTOR = REPO_ROOT / "deploy/monitoring/otel-collector/config.yaml"
ALLOWED_OTEL = {
    "TRACING_ENABLED",
    "OTEL_EXPORTER_OTLP_ENDPOINT",
    "OTEL_EXPORTER_OTLP_PROTOCOL",
    "OTEL_EXPORTER_OTLP_HEADERS",
    "OTEL_SERVICE_NAME",
    "OTEL_RESOURCE_ATTRIBUTES",
    "OTEL_TRACES_SAMPLER",
    "OTEL_TRACES_SAMPLER_ARG",
    "OTEL_BSP_MAX_QUEUE_SIZE",
    "OTEL_BSP_SCHEDULE_DELAY",
    "OTEL_PYTHON_FASTAPI_EXCLUDED_URLS",
}
TRACED = ("backend", "celery-worker", "celery-cloud-asr-worker", "ot-engine")


def _services() -> dict[str, dict[str, Any]]:
    services: dict[str, dict[str, Any]] = yaml.safe_load(OVERLAY.read_text())["services"]
    return services


def test_collector_and_store_are_profiled_and_pinned() -> None:
    services = _services()
    for name in ("otel-collector", "jaeger"):
        svc = services[name]
        assert svc["profiles"] == ["monitoring"], name
        assert re.search(r"@sha256:[0-9a-f]{64}$", svc["image"]), name


def test_collector_pipeline_is_limited_batched_and_forwarded() -> None:
    config = yaml.safe_load(COLLECTOR.read_text())
    pipeline = config["service"]["pipelines"]["traces"]
    assert pipeline["receivers"] == ["otlp"]
    assert pipeline["processors"] == ["memory_limiter", "batch"]
    assert pipeline["exporters"] == ["otlp/jaeger"]
    assert config["receivers"]["otlp"]["protocols"]["http"]["endpoint"] == "0.0.0.0:4318"
    assert "limit_mib" in config["processors"]["memory_limiter"]


def test_traced_services_name_only_the_designed_variables() -> None:
    services = _services()
    for name in TRACED:
        env = services[name]["environment"]
        names = {item.split("=", 1)[0] for item in env}
        assert names <= ALLOWED_OTEL, (name, names - ALLOWED_OTEL)
        assert {"TRACING_ENABLED", "OTEL_SERVICE_NAME", "OTEL_EXPORTER_OTLP_ENDPOINT"} <= names
