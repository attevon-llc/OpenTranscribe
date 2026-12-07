"""Every registered Celery task has a ``task_routes`` entry or a written reason (#1268).

A task with no route lands on the default ``celery`` queue whenever its caller does not
pass ``queue=`` itself. Five tasks shipped that way and were reported only by a worker
startup log line (``_validate_task_routes``) on a cloud deployment. This test turns that
log line into a failure, using the same ``unrouted_task_names()`` the worker calls, so
the runtime check and the test cannot disagree.

It also forbids a decorator-level ``queue=``: Celery merges the route UNDER the task's
own options (``celery.app.routes.Router.route`` -> ``lpmerge(route, options)``), so a
decorator queue silently overrides ``task_routes`` and the routing table stops being the
single source of truth it is documented as.
"""

from __future__ import annotations

from app.core.celery import celery_app
from app.core.celery import unrouted_task_names
from app.core.celery_routing import INTENTIONALLY_UNROUTED_TASKS
from app.core.queues import CeleryQueues

# The five tasks issue #1268 found unrouted, with the queue each must reach.
_ISSUE_1268_ROUTES = {
    "chat.retention_sweep": CeleryQueues.UTILITY,
    "pipeline_timing.flush_tail": CeleryQueues.UTILITY,
    "recovery.youtube_metadata_fetch": CeleryQueues.CPU,
    "recovery.youtube_metadata_backfill": CeleryQueues.CPU,
    "recovery.media_duration_backfill": CeleryQueues.CPU,
}


def _registered_app_tasks() -> set[str]:
    celery_app.loader.import_default_modules()  # register every module in `include=`
    return {
        name
        for name in celery_app.tasks
        if not name.startswith("celery.")
        and getattr(celery_app.tasks[name], "__module__", "").startswith("app.")
    }


def test_registry_is_populated_so_the_route_check_is_not_vacuous():
    registered = _registered_app_tasks()
    # An empty or half-imported registry would make the completeness check pass on nothing.
    assert len(registered) >= 90, f"only {len(registered)} tasks registered"
    assert set(_ISSUE_1268_ROUTES) <= registered
    assert set(INTENTIONALLY_UNROUTED_TASKS) <= registered, (
        "an allowlist entry names a task that no longer exists — delete it"
    )


def test_every_registered_task_has_a_route_or_a_written_reason():
    _registered_app_tasks()
    assert unrouted_task_names() == [], (
        "these tasks would fall to the default 'celery' queue: add a task_routes entry in "
        "app/core/celery.py, or (call-time routing only) an INTENTIONALLY_UNROUTED_TASKS "
        "entry with its reason"
    )


def test_allowlist_entries_carry_a_reason_and_no_static_route():
    routes = celery_app.conf.task_routes
    assert {"transcription.gpu_transcribe", "transcription.cpu_transcribe"} <= set(
        INTENTIONALLY_UNROUTED_TASKS
    )
    for name, reason in INTENTIONALLY_UNROUTED_TASKS.items():
        assert reason.strip(), f"{name} is allowlisted without a reason"
        assert name not in routes, f"{name} is both routed and allowlisted as unrouted"


def test_issue_1268_tasks_route_to_a_queue_every_deployment_drains():
    for name, queue in _ISSUE_1268_ROUTES.items():
        assert celery_app.conf.task_routes[name] == {"queue": queue}, name
        # What a bare .delay()/send_task actually publishes to, not just the table entry.
        options = celery_app.amqp.router.route({}, name)
        assert options["queue"].name == queue, name


def test_no_task_pins_a_queue_in_its_decorator():
    pinned = sorted(
        name
        for name in _registered_app_tasks()
        if getattr(celery_app.tasks[name], "queue", None) is not None
    )
    assert pinned == [], (
        "a decorator queue= overrides task_routes silently; route these in "
        "app/core/celery.py instead"
    )


def test_a_task_leaked_from_another_celery_app_is_not_counted():
    """A task defined outside ``app.`` (a test's throwaway Celery app) must not trip the check.

    Celery shares @app.task registrations across apps, so in CI's single-process full run
    ``test_abort_requeue_contract``'s ``guard.*`` tasks landed in ``celery_app.tasks`` and the
    completeness check failed on them. Whether that leak happens depends on test order, so this
    registers a foreign task directly instead of relying on it, and removes it afterwards so
    nothing else in the process sees it.
    """
    from celery import Celery

    throwaway = Celery("leak_probe", broker="memory://", backend="cache+memory://")

    @throwaway.task(name="leak_probe.unrouted")
    def _unrouted():
        return None

    celery_app.loader.import_default_modules()
    celery_app.tasks.register(_unrouted)
    try:
        assert "leak_probe.unrouted" in celery_app.tasks
        assert "leak_probe.unrouted" not in unrouted_task_names()
    finally:
        celery_app.tasks.unregister("leak_probe.unrouted")


def test_the_tenant_backfill_task_is_registered_by_include_and_routed():
    # A route for a task no worker registers is meaningless (and test_celery_app_resolution
    # rejects it): the module must be in include=, so a plain worker import registers it.
    assert "tenant_backfill_organization_id" in _registered_app_tasks()
    assert celery_app.conf.task_routes["tenant_backfill_organization_id"] == {"queue": "cpu"}
    assert "tenant_backfill_organization_id" not in unrouted_task_names()
