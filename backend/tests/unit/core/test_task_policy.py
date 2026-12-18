"""The three task policies are Celery class attributes (task guide, "Custom task classes") (JOB-2)."""

from __future__ import annotations

from app.core.celery import celery_app
from app.core.task_policy import TRANSIENT_EXCEPTIONS
from app.core.task_policy import DurableTask
from app.core.task_policy import OneShotTask
from app.core.task_policy import TransientTask


def test_none_is_one_attempt_with_early_acknowledgement() -> None:
    assert OneShotTask.max_retries == 0
    assert not OneShotTask.acks_late
    assert not getattr(OneShotTask, "autoretry_for", ())


def test_transient_retries_the_transient_errors_with_backoff_and_jitter() -> None:
    assert TransientTask.autoretry_for == TRANSIENT_EXCEPTIONS
    assert (TransientTask.retry_backoff, TransientTask.retry_backoff_max) == (30, 600)
    assert TransientTask.retry_jitter is True
    assert TransientTask.max_retries == 4
    assert not TransientTask.acks_late


def test_durable_is_transient_plus_late_acknowledgement() -> None:
    assert issubclass(DurableTask, TransientTask)
    assert DurableTask.acks_late is True
    assert DurableTask.reject_on_worker_lost is True
    assert DurableTask.autoretry_for == TRANSIENT_EXCEPTIONS


def test_transient_exceptions_cover_every_error_the_tasks_retried_before() -> None:
    for error in (ConnectionError, TimeoutError, OSError):
        assert issubclass(error, TRANSIENT_EXCEPTIONS)
    assert not issubclass(ValueError, TRANSIENT_EXCEPTIONS)
    assert not issubclass(KeyError, TRANSIENT_EXCEPTIONS)


def test_autoretry_wraps_a_task_that_only_names_a_policy() -> None:
    """Celery adds the retry wrapper from the base class attributes, not only from options."""
    celery_app.loader.import_default_modules()
    task = celery_app.tasks["auth_mail.password_reset"]
    assert hasattr(task, "_orig_run")
    assert tuple(task.autoretry_for) == TRANSIENT_EXCEPTIONS
