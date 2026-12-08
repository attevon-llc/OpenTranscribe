"""Start the voiceprint upgrade at boot when there is a legacy speaker index to migrate.

Called once per boot window from ``app/startup/maintenance._run_voiceprint_upgrade_detect``
(``run_once_per_boot("voiceprint_upgrade_detect")``), after ``ensure_indices_exist`` has created
``speakers_v5`` and moved the ``speakers`` alias onto it (plan §1.1).

There is something to migrate when v5's ``_meta.migrated_from`` names the index the alias left,
or when any legacy speaker index (``speakers_v3``, ``speakers_v4``, ``speakers_v3_backup``,
``speakers_v5_retired``) still exists. A v5 whose ``_meta.model_revision`` is not the pinned
voiceprint identity (a new embedding recipe) is first retired to ``speakers_v5_retired``
(``retire.py``), which then is the source like any legacy index. ``media_file.embedding_mode``
is deliberately not an input (deviation DV-3): a file with a mode and no legacy vector has
nothing to migrate. A fresh install has neither and
creates nothing. A ``complete`` run means the upgrade already happened: nothing either.

Replicas: the election makes one replica ask, and the one-open-run partial unique index behind
``repository.create_run_if_absent`` makes a second caller read the first one's run instead of
creating another. Only a newly created run gets a step: an open one already has its chain, or
the watchdog re-enqueues it. Services never import tasks, so the step is sent by name.
"""

from __future__ import annotations

import enum
import logging

from app.core.celery import celery_app
from app.core.embedding_models import get_speaker_index_v3
from app.core.embedding_models import get_speaker_index_v3_backup
from app.core.embedding_models import get_speaker_index_v4
from app.core.embedding_models import get_speaker_index_v5_retired
from app.services.opensearch_service.indices import ensure_speaker_index_v5
from app.services.voiceprint_upgrade import _db
from app.services.voiceprint_upgrade import repository as repo
from app.services.voiceprint_upgrade import retire
from app.services.voiceprint_upgrade import source_index
from app.services.voiceprint_upgrade.control import STEP_TASK
from app.services.voiceprint_upgrade.vocab import LegacyKind

logger = logging.getLogger(__name__)


class Detection(enum.StrEnum):
    """What boot detection did (logged, and asserted on by the tests)."""

    NO_INDEX = "no_index"  # OpenSearch is not configured: nothing can be read
    FRESH = "fresh"  # no legacy index and no migrated_from: nothing to migrate
    ALREADY_COMPLETE = "already_complete"
    OPEN = "open"  # a run is already open; its chain (or the watchdog) carries it
    STARTED = "started"


def _legacy_kind(index: str) -> LegacyKind:
    """``v4`` (256-d) for ``speakers_v4`` and the retired v5, else ``v3`` (512-d)."""
    if index in (get_speaker_index_v4(), get_speaker_index_v5_retired()):
        return LegacyKind.V4
    return LegacyKind.V3


def _source(migrated_from: str | None, present: list[str]) -> str | None:
    """The index the run reads: the one the alias left, else the newest legacy index there is."""
    if migrated_from:
        return migrated_from
    for name in (
        get_speaker_index_v5_retired(),
        get_speaker_index_v4(),
        get_speaker_index_v3(),
        get_speaker_index_v3_backup(),
    ):
        if name in present:
            return name
    return None


def detect_and_start() -> Detection:
    """Create the upgrade run and send its first step when a legacy index needs migrating.

    Raises:
        OpenSearchUnavailableError: The cluster could not answer (the startup wrapper logs it;
            the next boot asks again).
        opensearchpy.exceptions.OpenSearchException: Retiring a stale v5 failed (the next boot
            resumes it).
    """
    state = ensure_speaker_index_v5()
    if state is None:
        return Detection.NO_INDEX
    if retire.retire_stale_v5() is not None:
        state = ensure_speaker_index_v5() or state
    present = source_index.present_legacy_indices()
    source = _source(state.meta.get("migrated_from"), present)
    if source is None:
        logger.info("Voiceprint upgrade: no legacy speaker index; nothing to migrate")
        return Detection.FRESH
    # A retired v5 exists only until a run from it completes (finish deletes it), so an earlier
    # complete run (from v3/v4, or from an older retirement) does not cover one that exists.
    retired_pending = source == get_speaker_index_v5_retired() and source in present
    with _db.session_scope() as db:
        if not retired_pending and repo.complete_run_exists(db):
            return Detection.ALREADY_COMPLETE
        run, created = repo.create_run_if_absent(db, _legacy_kind(source), source)
        db.commit()
    if not created:
        logger.info("Voiceprint upgrade %s is already open (%s)", run.uuid, run.state)
        return Detection.OPEN
    celery_app.send_task(STEP_TASK, args=[run.uuid])
    logger.info("Voiceprint upgrade %s started from %s (%s)", run.uuid, source, run.legacy_kind)
    return Detection.STARTED
