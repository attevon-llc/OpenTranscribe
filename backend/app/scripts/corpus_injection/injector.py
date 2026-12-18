"""Turn a parsed meeting into real rows, then hand off to the real indexer.

The rule this module exists to enforce: **an eval harness that indexes documents
its own way measures a fiction.** So nothing here writes to OpenSearch. It
creates the same ``MediaFile`` / ``Speaker`` / ``TranscriptSegment`` rows the
transcription pipeline creates and then dispatches
``index_transcript_search_task`` — the identical task
``tasks/transcription/finalize`` dispatches — so chunking, speaker-turn grouping,
neural embedding and the chunk document body are all production code paths.

Why the rows are safe to create directly (nothing fires on insert, no beat job re-runs
ASR on a COMPLETED row, ``completed_at`` stays NULL, no object is needed in storage) is
written down once, with its evidence, in ``app.services.transcript_import.writer``, which
this module and the transcript importer both write through.
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.media import MediaFile
from app.models.transcript_segment import TranscriptSegment
from app.scripts.corpus_injection import eval_rows
from app.scripts.corpus_injection.model import InjectionRecord
from app.services.transcript_import import ids
from app.services.transcript_import import rows as rowbuild
from app.services.transcript_import import writer
from app.services.transcript_import.model import MeetingDoc
from app.services.transcript_import.timings import resolve_timings

logger = logging.getLogger(__name__)

RAG_EVAL_KEY = eval_rows.RAG_EVAL_KEY

TurnRows = list[dict[str, object]]


def _refresh_recorded_date(media_file: MediaFile, doc: MeetingDoc) -> None:
    """Resolve this row's recording date from the corpus record (and the filename).

    The corpus record is this row's container: it has no media, so nothing else can play
    that part. ``writer.refresh_recorded_date`` runs it through the SAME resolver a real
    upload uses.

    ⚠️ **This is the injector writing what ingest would write, not the product reading eval
    metadata.** The date is also in ``metadata_important['rag_eval']``, and no product code
    may read it there: a retrieval or aggregation path consulting that block would be
    scoring the corpus against its own answer key, and the number would measure nothing.
    The product only ever reads ``media_file.recorded_date``.

    Without this, every injected meeting is dated to the injection run — ``upload_time``
    had exactly ONE distinct value across all 432 files while the meetings span a year.
    """
    writer.refresh_recorded_date(media_file, [eval_rows.recorded_date_candidate(doc)])


def _upsert_media_file(
    db: Session, doc: MeetingDoc, user_id: int, seed: str, tool_version: str, digest: str
) -> tuple[MediaFile, str]:
    return writer.upsert_media_file(
        db,
        file_uuid=ids.file_uuid(doc.corpus, doc.meeting_id, seed),
        user_id=user_id,
        filename=f"{doc.corpus}__{doc.meeting_id}.transcript",
        title=doc.title,
        language=doc.language,
        content_type=eval_rows.INJECTED_CONTENT_TYPE,
        duration=doc.duration,
        metadata_important=eval_rows.eval_metadata(doc, seed, tool_version, digest),
        storage_path_for=lambda file_id: eval_rows.storage_path(user_id, file_id, doc.meeting_id),
        date_candidates=[eval_rows.recorded_date_candidate(doc)],
    )


def _get_or_create_speakers(
    db: Session, doc: MeetingDoc, media_file: MediaFile, user_id: int, seed: str
) -> dict[str, int]:
    return writer.get_or_create_speakers(
        db,
        doc.speakers,
        media_file,
        user_id,
        lambda label: ids.speaker_uuid(doc.corpus, doc.meeting_id, seed, label),
    )


def _is_unchanged(db: Session, existing: MediaFile, digest: str) -> bool:
    """True when a previous run already wrote exactly this content."""
    prior = (existing.metadata_important or {}).get(RAG_EVAL_KEY, {})
    if prior.get("content_sha256") != digest:
        return False
    has_segments = db.scalar(
        select(TranscriptSegment.id).where(TranscriptSegment.media_file_id == existing.id).limit(1)
    )
    return has_segments is not None


def _is_protected(db: Session, file_id: int) -> bool:
    """Whether the file is held or quarantined (``purge_file_guard.protected_file_pred``)."""
    from app.services.privacy.purge_file_guard import protected_file_pred

    query = select(MediaFile.id).where(MediaFile.id == file_id, protected_file_pred())
    return db.execute(query).first() is not None


def _left_alone(
    db: Session, doc: MeetingDoc, seed: str, existing: MediaFile, digest: str, action: str
) -> tuple[InjectionRecord, TurnRows]:
    """The record and turn table of a file this run does not rewrite (``action`` says why)."""
    _, turn_rows, nudged = rowbuild.build_segment_rows(doc, seed, media_file_id=existing.id)
    stored = int(
        db.scalar(
            select(func.count(TranscriptSegment.id)).where(
                TranscriptSegment.media_file_id == existing.id
            )
        )
        or 0
    )
    record = _record(doc, existing, digest, action, stored)
    record.extra["duplicate_spans_nudged"] = nudged
    return record, turn_rows


def inject_meeting(
    db: Session,
    doc: MeetingDoc,
    user_id: int,
    seed: str = "",
    tool_version: str = "unknown",
    min_alignment_rate: float = 0.8,
    force: bool = False,
) -> tuple[InjectionRecord, TurnRows]:
    """Create or refresh the rows for one meeting. Does not dispatch indexing.

    Idempotent: ``file_uuid`` is a pure function of ``(corpus, seed,
    meeting_id)``, so a second run finds the same row. When the content hash is
    unchanged and segments exist, the rows are left alone and the record is
    marked ``skipped`` — but the manifest's turn table is still returned, rebuilt
    deterministically, so a re-run produces a complete manifest.
    """
    resolve_timings(doc, min_alignment_rate=min_alignment_rate)
    digest = ids.content_sha256(doc.turns)
    file_uuid = ids.file_uuid(doc.corpus, doc.meeting_id, seed)

    existing = db.execute(select(MediaFile).where(MediaFile.uuid == file_uuid)).scalar_one_or_none()
    if existing is not None and _is_protected(db, int(existing.id)):
        # A legal hold or a quarantine freezes the file as it stands (``hold_guard``), even an
        # injected one: not even the recorded date is refreshed.
        return _left_alone(db, doc, seed, existing, digest, "skipped_protected")
    if existing is not None and not force and _is_unchanged(db, existing, digest):
        # The skip path still refreshes the recorded date, and deliberately nothing else.
        #
        # "Unchanged" is a statement about the meeting's CONTENT — the segment hash. It is
        # not a statement about the row's derived metadata, which can gain a field the row
        # predates: `recorded_date` is exactly that, added in v390. Without this, a corpus
        # injected before v390 could never acquire its dates except through `--force`,
        # which deletes and reinserts every segment and therefore re-chunks and re-indexes
        # the file. For an eval corpus that is the expensive answer AND the dangerous one:
        # it moves segment ids and chunk boundaries, so every retrieval baseline measured
        # against the previous injection stops being comparable.
        #
        # Writing it here touches no segment, dispatches no indexing, and leaves the
        # OpenSearch index untouched — the date filter reads Postgres.
        _refresh_recorded_date(existing, doc)
        db.flush()
        return _left_alone(db, doc, seed, existing, digest, "skipped")

    media_file, action = _upsert_media_file(db, doc, user_id, seed, tool_version, digest)
    speaker_ids = _get_or_create_speakers(db, doc, media_file, user_id, seed)
    segment_rows, turn_rows, nudged = rowbuild.build_segment_rows(
        doc, seed, media_file_id=media_file.id, speaker_ids=speaker_ids
    )

    writer.write_segments(db, media_file.id, segment_rows)

    record = _record(doc, media_file, digest, action, len(segment_rows))
    record.extra["duplicate_spans_nudged"] = nudged
    return record, turn_rows


def _record(
    doc: MeetingDoc, media_file: MediaFile, digest: str, action: str, segment_count: int
) -> InjectionRecord:
    return InjectionRecord(
        corpus=doc.corpus,
        meeting_id=doc.meeting_id,
        file_uuid=str(media_file.uuid),
        media_file_id=media_file.id,
        title=doc.title,
        turn_count=len(doc.turns),
        segment_count=segment_count,
        word_count=doc.word_count,
        speaker_count=len(doc.speakers),
        duration_seconds=round(doc.duration, 3),
        timing_source=doc.timing.source,
        timing_reference=doc.timing.reference,
        timing_aligned_turns=doc.timing.aligned_turns,
        timing_alignment_rate=round(doc.timing.alignment_rate, 4),
        synthetic_timing_params=doc.timing.params,
        content_sha256=digest,
        language=doc.language,
        action=action,
        extra=dict(doc.extra),
    )


def dispatch_indexing(record: InjectionRecord, user_id: int, mode: str = "celery") -> str | None:
    """Hand the file to the production search-indexing task.

    ``celery`` publishes to the broker so the real embedding worker does the work
    — identical to what ``finalize`` does after a transcription. ``eager`` runs
    the same task function in this process for environments with no reachable
    broker; the code path is the same, only the executor differs. ``none`` skips
    it, for a rows-only run.
    """
    if mode == "none":
        return None
    from app.tasks.search.search_indexing_task import index_transcript_search_task

    args = [record.media_file_id, record.file_uuid, user_id]
    if mode == "eager":
        return _run_eager(index_transcript_search_task, args)
    return str(index_transcript_search_task.delay(*args).id)


def _run_eager(task: Any, args: list[Any]) -> str:
    """Run the indexing task in this process, ONCE, and raise if it failed.

    ``Task.apply`` runs a ``self.retry`` at once and in-process, so a failing dependency (an
    engine that cannot embed) repeats for the whole retry horizon, and the caller meets the
    failure as a timeout. ``retries=`` starts the attempt counter at the ceiling
    (https://docs.celeryq.dev/en/stable/reference/celery.app.task.html#celery.app.task.Task.apply),
    so the task's own budget check reports a terminal failure instead of retrying, and the
    task's error text reaches the caller.

    Raises:
        IndexingFailedError: The task raised, or returned ``status: failed``.
    """
    from app.services.search import index_retry

    result = task.apply(args=args, retries=index_retry.max_retry_attempts())
    outcome = result.result
    if result.failed():
        raise IndexingFailedError(f"search indexing raised: {outcome}")
    if isinstance(outcome, dict) and outcome.get("status") == "failed":
        raise IndexingFailedError(f"search indexing failed: {outcome.get('error')}")
    return str(result.id)


class IndexingFailedError(RuntimeError):
    """The eager indexing run failed; the message is the task's own error text."""


def dispatch_redaction(
    db: Session, record: InjectionRecord, user_id: int, mode: str = "celery"
) -> str | None:
    """Hand the file to the production redaction-detection task, when the owner masks.

    The transcription pipeline does this from
    ``tasks/transcription/enrich._dispatch_redaction`` once a file completes.
    Injection is the only writer that produces a COMPLETED file with a transcript
    *without* entering that pipeline, so nothing did it here — and the consequence is
    not cosmetic. ``api/endpoints/files/redaction_gate._redaction_pending`` withholds a
    transcript whose ``redaction_status`` is anything but ``done``/``failed``, so for
    an owner with redaction enabled every injected meeting reads back as
    ``transcript_segments: []`` with ``redaction_pending: true`` until it is opened
    once and scanned one file at a time. The RAG eval harness never saw it because it
    calls ``retrieve_chunks`` in process and never touches the HTTP read surface.

    Gated on the owner's effective config, exactly as ``_dispatch_redaction`` is:
    redaction is opt-out, and a deployment that never enabled it must not pay a CPU
    scan per injected meeting. Those rows keep ``redaction_status`` NULL, which is
    what a real transcription leaves behind too and which no read gate acts on while
    the reader's policy is disabled.

    Deliberately **not** "write ``done`` and move on". ``done`` means a scan finished,
    and ``media_file.redaction_coverage`` records which detectors ran; a row asserting
    ``done`` with no coverage is the "complete-looking span cache with no PII in it"
    that ``services/redaction/llm_guard`` exists to refuse — every masking call would
    then return the transcript verbatim while reporting success.

    Args:
        db: Session the rows were written through. Required rather than opened here
            because the caller has already committed the rows this reads against, and
            a second connection could not see a caller who has not.
        record: The meeting that was just injected.
        user_id: The owner whose policy decides whether a scan is needed.
        mode: ``celery`` publishes to the broker (the production path), ``eager`` runs
            the task in this process — which loads the Presidio/toxicity models here,
            so it is for a broker-less environment, not a speed-up — and ``none``
            skips it for a rows-only run.

    Returns:
        The task id, or ``None`` when no scan was queued.
    """
    if mode == "none":
        return None

    from app.services.redaction.config import resolve_effective_config

    cfg = resolve_effective_config(db, user_id)
    if not cfg.enabled:
        logger.info(
            "Redaction off for owner of %s; injected rows keep redaction_status NULL",
            record.file_uuid,
        )
        return None

    from app.tasks.redaction.redaction_task import redaction_detect_task

    kwargs = {"file_id": record.media_file_id, "user_id": user_id}
    if mode == "eager":
        return str(redaction_detect_task.apply(kwargs=kwargs).id)
    return str(redaction_detect_task.delay(**kwargs).id)
