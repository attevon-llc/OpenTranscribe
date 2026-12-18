"""The three task policies every Celery task is registered under (JOB-2).

A task names one policy with ``base=`` on its decorator instead of repeating retry, backoff and
acknowledgement options. Celery documents the mechanism as custom task classes: class
attributes are the defaults, and an option passed to the decorator overrides them
(<https://docs.celeryq.dev/en/v5.7.0/userguide/tasks.html#custom-task-classes>). Automatic retry
reads ``autoretry_for``, ``retry_backoff``, ``retry_backoff_max`` and ``retry_jitter`` from the
task through ``getattr``, so they work as class attributes
(<https://docs.celeryq.dev/en/v5.7.0/userguide/tasks.html#automatic-retry-for-known-exceptions>).

``none``
    One attempt, early acknowledgement. Nothing re-runs the task but its next trigger.
``transient``
    Retries the errors in :data:`TRANSIENT_EXCEPTIONS` with exponential backoff and jitter.
``durable``
    ``transient`` plus ``acks_late`` and ``reject_on_worker_lost``. Only for a task that is safe
    to run twice: with late acknowledgement "the task may be executed multiple times should the
    worker crash" (Celery task guide, "Should I use retry or acks_late?").

A task that needs another value keeps the option on its decorator and is listed in
:data:`TASK_POLICY_EXCEPTIONS` with the reason. The list only shrinks
(``tests/unit/core/test_task_policy.py``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar
from typing import Final

import urllib3.exceptions
from celery import Task
from minio.error import MinioException
from opensearchpy.exceptions import OpenSearchException
from sqlalchemy.exc import OperationalError

from app.core.exceptions import EmailTransientError
from app.core.exceptions import StorageUnavailableError

#: The union of the ``autoretry_for`` tuples the tasks declared before this module (ruling K4),
#: less the errors defined above ``app.core`` (``EngineBusyError``, ``EngineDeadlineError``,
#: ``EngineUnavailableError``, ``MediaUnavailableError``, ``PlaybackUnavailableError``,
#: ``RestampIncompleteError``): the layering contract forbids ``app.core`` importing them, so the
#: three tasks that retry them extend this tuple on their decorator and are recorded exceptions.
#: ``OSError`` already covers ``ConnectionError``, ``TimeoutError`` and ``IOError``.
TRANSIENT_EXCEPTIONS: Final[tuple[type[BaseException], ...]] = (
    OSError,
    MinioException,
    urllib3.exceptions.HTTPError,
    OperationalError,
    OpenSearchException,
    EmailTransientError,
    StorageUnavailableError,
)

#: Task options a policy owns. An option on a decorator that is not listed here is not a policy
#: concern (``name``, ``bind``, ``priority``, ``ignore_result``, ``rate_limit``).
POLICY_ATTRIBUTES: Final = (
    "max_retries",
    "default_retry_delay",
    "autoretry_for",
    "retry_backoff",
    "retry_backoff_max",
    "retry_jitter",
    "acks_late",
    "reject_on_worker_lost",
    "soft_time_limit",
    "time_limit",
)


class OneShotTask(Task):
    """Policy ``none``: one attempt, early acknowledgement."""

    abstract = True
    policy: ClassVar[str] = "none"
    max_retries = 0


class TransientTask(Task):
    """Policy ``transient``: retry the transient errors, 30 s doubling up to 600 s, with jitter."""

    abstract = True
    policy: ClassVar[str] = "transient"
    autoretry_for = TRANSIENT_EXCEPTIONS
    retry_backoff = 30
    retry_backoff_max = 600
    retry_jitter = True
    max_retries = 4


class DurableTask(TransientTask):
    """Policy ``durable``: ``transient`` plus late acknowledgement, for idempotent tasks only."""

    abstract = True
    policy: ClassVar[str] = "durable"
    acks_late = True
    reject_on_worker_lost = True


POLICIES: Final = {cls.policy: cls for cls in (OneShotTask, TransientTask, DurableTask)}


@dataclass(frozen=True)
class PolicyException:
    """A task that keeps its own value for ``attributes`` on its decorator, and why."""

    attributes: frozenset[str]
    reason: str


def _exception(reason: str, *attributes: str) -> PolicyException:
    return PolicyException(frozenset(attributes), reason)


_MANUAL = "calls self.retry() itself; the count and delay are part of how it polls or retries"
_LIMIT = "a hard and soft time limit sized to this task's longest run"
_POLL = "polls by retrying itself; max_retries is the poll budget, not an error budget"

#: Task name -> the policy options it overrides. The test compares this with the registered
#: tasks both ways, so an override that is not listed, or one that equals the policy, fails.
TASK_POLICY_EXCEPTIONS: Final[dict[str, PolicyException]] = {
    "detect_speaker_attributes": _exception(
        _POLL + "; " + _LIMIT, "max_retries", "soft_time_limit", "time_limit"
    ),
    "detect_speaker_attributes_batch": _exception(_LIMIT, "soft_time_limit", "time_limit"),
    "download.media_url": _exception(_MANUAL, "max_retries"),
    "extract_speaker_embeddings": _exception(_MANUAL, "max_retries"),
    "ai.extract_topics": _exception(_MANUAL, "max_retries"),
    "index_transcript_search": _exception(_MANUAL, "max_retries", "default_retry_delay"),
    "live.assemble_archive": _exception(
        "an archive outage can outlast the default budget: 8 retries up to 900 s; also retries "
        "the engine and media errors; " + _LIMIT,
        "autoretry_for",
        "max_retries",
        "retry_backoff_max",
        "soft_time_limit",
        "time_limit",
    ),
    "media.generate_waveform": _exception(_MANUAL, "max_retries", "default_retry_delay"),
    "media.pre_render_playback": _exception(_POLL, "max_retries"),
    "media.purge_playback_cache": _exception(
        "a short, bounded wait for the playback service: 5 s up to 300 s, 10 retries; also retries "
        "PlaybackUnavailableError",
        "autoretry_for",
        "max_retries",
        "retry_backoff",
        "retry_backoff_max",
    ),
    "org_content_transfer.restamp": _exception(
        "an OpenSearch outage can outlast the default budget: 8 retries up to 900 s; also retries "
        "RestampIncompleteError",
        "autoretry_for",
        "max_retries",
        "retry_backoff_max",
    ),
    "privacy.export_build": _exception(
        "a build that already ran long is retried only twice; " + _LIMIT,
        "max_retries",
        "soft_time_limit",
        "time_limit",
    ),
    "privacy.retention_sweep": _exception(_LIMIT, "soft_time_limit", "time_limit"),
    "propagate_speaker_rename": _exception(_MANUAL, "max_retries", "default_retry_delay"),
    "propagate_title_rename": _exception(_MANUAL, "max_retries", "default_retry_delay"),
    "realign_edited_segment": _exception(_MANUAL, "max_retries", "default_retry_delay"),
    "recovery.youtube_metadata_backfill": _exception(_MANUAL, "max_retries"),
    "recovery.youtube_metadata_fetch": _exception(_MANUAL, "max_retries"),
    "redaction.detect": _exception(_MANUAL, "max_retries", "default_retry_delay"),
    "search.availability_reconcile": _exception(
        _POLL + "; a beat run must fail loudly, so only its own retries apply",
        "autoretry_for",
        "max_retries",
    ),
    "speaker.cluster_for_file": _exception(_MANUAL, "max_retries", "default_retry_delay"),
    "speaker.recluster_all": _exception(_MANUAL, "max_retries", "default_retry_delay"),
    "system.health_check": _exception(
        "must end before the next beat run (HEALTH_CHECK_MAX_RUNTIME)",
        "soft_time_limit",
        "time_limit",
    ),
    "system.reclaim_lost_tasks": _exception(_LIMIT, "soft_time_limit", "time_limit"),
    "system.reclaim_orphaned_deliveries": _exception(_LIMIT, "soft_time_limit", "time_limit"),
    "telemetry.usage_report": _exception(_LIMIT, "soft_time_limit", "time_limit"),
    "download.prepare_transcript_document": _exception(_LIMIT, "soft_time_limit"),
    "transcription.engine_job": _exception(_POLL, "max_retries"),
    "transcription.gpu_transcribe": _exception(
        "a stage a user is waiting on: one fast retry, 1 s up to 30 s",
        "max_retries",
        "retry_backoff",
        "retry_backoff_max",
    ),
    "transcription.postprocess": _exception(
        "a stage a user is waiting on: two fast retries, 1 s up to 60 s",
        "max_retries",
        "retry_backoff",
        "retry_backoff_max",
    ),
    "transcription.preprocess": _exception(
        "a stage a user is waiting on: two fast retries, 1 s up to 60 s",
        "max_retries",
        "retry_backoff",
        "retry_backoff_max",
    ),
    "update_file_tags_index": _exception(_MANUAL, "max_retries", "default_retry_delay"),
    "voiceprint_upgrade.step": _exception(
        "never re-run by Celery: the step driver owns its own retry", "max_retries"
    ),
}
