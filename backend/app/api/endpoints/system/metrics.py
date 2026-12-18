"""Prometheus scrape endpoints.

Mounted at the application ROOT (no ``/api`` prefix), next to ``/health``.
Unauthenticated by design — parity with ``/health``, no sensitive payload,
nginx-denied (``location = /metrics { deny all; return 404; }``, and the same for
``/metrics/queues``), and the host port is LAN-only. Prometheus scrapes
``backend:8080/metrics`` over the compose network.

- ``/metrics`` — every collector. Queue gauges are sampled per scrape; the
  backup/media-mirror projection is DB-backed and refreshed at most once per
  ``backup_metrics.JOB_METRICS_TTL_SECONDS`` (issue #1001), as is the governance audit
  outbox's ``audit_outbox_stuck_events``. With an engine fleet (``OT_ENGINE_FLEET``), the
  ``ot_dispatch_*`` / ``ot_fleet_*`` gauges are read from the engine registry per render.
- ``/metrics/queues`` — ONLY the per-queue Celery gauges (``celery_queue_depth``,
  ``celery_queue_reserved``, ``celery_queue_orphaned``,
  ``celery_queue_oldest_unacked_age_seconds``, ``celery_queue_oldest_message_age_seconds``),
  from one pipelined Redis round trip
  (plus one MGET of run leases when a transcription stage is unacked) and no
  database access. Sized for autoscalers that poll every few seconds and need
  nothing else; the full page renders every HTTP histogram series in the process.

Defined as plain ``def`` so Starlette runs them in the threadpool — the sync
Redis pipeline in ``update_queue_depths`` never blocks the event loop.
"""

import threading
import time

from fastapi import APIRouter
from fastapi import Depends
from prometheus_client import CONTENT_TYPE_LATEST
from prometheus_client import CollectorRegistry
from prometheus_client import generate_latest
from sqlalchemy.orm import Session
from starlette.responses import Response

from app.core import metrics_multiprocess
from app.core.celery_metrics import update_queue_depths
from app.core.metrics import celery_queue_depth
from app.core.metrics import celery_queue_oldest_message_age_seconds
from app.core.metrics import celery_queue_oldest_unacked_age_seconds
from app.core.metrics import celery_queue_orphaned
from app.core.metrics import celery_queue_reserved
from app.db.base import get_db
from app.engine_client.fleet_metrics import refresh_fleet_metrics
from app.services.audit.audit_outbox import refresh_stuck_gauge
from app.services.jobs.lease_metrics import update_transcription_lease_metrics
from app.services.system.backup_metrics import refresh_job_metrics

router = APIRouter()

# The same Gauge objects the default registry holds, rendered on their own so the
# queue page never walks the rest of the process's collectors.
_QUEUE_REGISTRY = CollectorRegistry(auto_describe=True)
_QUEUE_REGISTRY.register(celery_queue_depth)
_QUEUE_REGISTRY.register(celery_queue_reserved)
_QUEUE_REGISTRY.register(celery_queue_orphaned)
_QUEUE_REGISTRY.register(celery_queue_oldest_unacked_age_seconds)
_QUEUE_REGISTRY.register(celery_queue_oldest_message_age_seconds)


# The full page walks every worker's mmap files and every histogram series (7.3% of GIL in
# the 100-user profile). Scrapers poll every 15 s or more, so a page rendered within this
# window is served again: concurrent or overlapping scrapes cost one render, not one each.
METRICS_PAGE_TTL_SECONDS = 5.0
_page_lock = threading.Lock()
_page: tuple[float, bytes] | None = None


def _render_page(db: Session) -> bytes:
    global _page
    with _page_lock:
        now = time.monotonic()
        if _page is not None and 0 <= now - _page[0] < METRICS_PAGE_TTL_SECONDS:
            return _page[1]
        update_queue_depths()
        update_transcription_lease_metrics(db)
        refresh_job_metrics(db)
        refresh_stuck_gauge(db)
        refresh_fleet_metrics()
        body = metrics_multiprocess.render_all()
        _page = (now, body)
        return body


@router.get("/metrics", include_in_schema=False)
def metrics(db: Session = Depends(get_db)) -> Response:
    """Render all collectors (every API worker's, in multiprocess mode) as Prometheus text.

    The page is reused for ``METRICS_PAGE_TTL_SECONDS``. The DB-backed projections of a render
    share this request's session; a page served from the reuse window never touches it.
    """
    return Response(_render_page(db), media_type=CONTENT_TYPE_LATEST)


@router.get("/metrics/queues", include_in_schema=False)
def queue_metrics() -> Response:
    """Render only the Celery queue gauges (Prometheus text format) for autoscalers."""
    update_queue_depths()
    return Response(generate_latest(_QUEUE_REGISTRY), media_type=CONTENT_TYPE_LATEST)
