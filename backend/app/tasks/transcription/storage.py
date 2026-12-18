"""Persistence of transcript segments and transcription status for the pipeline."""

import datetime
import logging
import uuid as uuid_module
from typing import Any

from sqlalchemy.orm import Session

from app.core.enums import DurationSource
from app.core.enums import FileStatus
from app.db.session_utils import get_refreshed_object
from app.models.media import MediaFile
from app.services.files.file_provenance import record_transcription_run
from app.services.files.file_route_queries import delete_file_segments
from app.services.transcription.pipeline_run_queries import bulk_insert_segments
from app.services.transcription.pipeline_run_queries import count_file_segments
from app.utils.language import normalize_language

logger = logging.getLogger(__name__)


def save_transcript_segments(db: Session, file_id: int, segments: list[dict[str, Any]]) -> None:
    """Save transcript segments to the database using bulk insert for efficiency.

    Uses SQLAlchemy's bulk insert to insert all segments in a single database
    roundtrip instead of individual INSERT statements per segment.

    Args:
        db: Database session
        file_id: Media file ID
        segments: List of processed segments with speaker information
    """
    import time

    start_time = time.perf_counter()

    if not segments:
        logger.info("No segments to save")
        return

    # Delete any existing segments for this file to prevent duplicates.
    # Recovery/retry code paths may re-run transcription without cleanup,
    # so this is the defensive single point of truth.
    existing_count = count_file_segments(db, file_id)
    live_draft = None
    if existing_count > 0:
        logger.warning(
            f"Found {existing_count} existing segments for file {file_id}, "
            f"deleting before re-saving {len(segments)} new segments"
        )
        # A live recording's draft is replaced by the batch result: what a person confirmed on
        # the draft is read now and given to the batch speakers below (services/live).
        from app.services.live.identity_carry import stash_live_draft

        live_draft = stash_live_draft(db, file_id)
        delete_file_segments(db, file_id)

    logger.info(f"Saving {len(segments)} transcript segments to database (bulk insert)")

    # Prepare all records for bulk insert
    overlap_count = 0
    records = []

    for segment in segments:
        is_overlap = segment.get("is_overlap", False)
        if is_overlap:
            overlap_count += 1

        # Get overlap_group_id and convert string UUID to proper UUID object if present
        overlap_group_id = segment.get("overlap_group_id")
        if overlap_group_id and isinstance(overlap_group_id, str):
            overlap_group_id = uuid_module.UUID(overlap_group_id)

        # Extract word-level timestamps if available
        words_data = segment.get("words")
        if words_data:
            words_data = [
                {
                    "word": w["word"],
                    "start": w["start"],
                    "end": w["end"],
                    "score": w.get("score", w.get("probability", 1.0)),
                }
                for w in words_data
                if "start" in w and "end" in w
            ]

        records.append(
            {
                "uuid": uuid_module.uuid4(),
                "media_file_id": file_id,
                "start_time": segment["start"],
                "end_time": segment["end"],
                "text": segment["text"],
                "speaker_id": segment.get("speaker_id"),
                "is_overlap": is_overlap,
                "overlap_group_id": overlap_group_id,
                "overlap_confidence": segment.get("overlap_confidence"),
                "words": words_data if words_data else None,
                "confidence": segment.get("confidence"),
            }
        )

    # Execute bulk insert - single database roundtrip for all segments
    bulk_insert_segments(db, records)
    # A re-run replaced the speakers the user had corrected; their corrections go to the
    # new speakers of the same audio before anything matches them (issue #1233). In the
    # same transaction, so the voiceprint stage never sees the segments without them.
    from app.services.speakers.speaker_correction_carryover import reapply_file_corrections

    reapply_file_corrections(db, file_id)
    if live_draft is not None:
        from app.services.live.identity_carry import carry_confirmed_identities

        carry_confirmed_identities(db, file_id, live_draft)
    db.commit()

    elapsed = time.perf_counter() - start_time
    if overlap_count > 0:
        logger.info(
            f"TIMING: save_transcript_segments completed in {elapsed:.3f}s - "
            f"Saved {len(segments)} segments ({overlap_count} overlapping)"
        )
    else:
        logger.info(
            f"TIMING: save_transcript_segments completed in {elapsed:.3f}s - "
            f"Saved {len(segments)} segments"
        )


def update_media_file_transcription_status(
    db: Session,
    file_id: int,
    segments: list[dict[str, Any]],
    language: str | None = "en",
    whisper_model: str | None = None,
    diarization_model: str | None = None,
    diarization_provider: str | None = None,
    embedding_mode: str | None = None,
    asr_provider: str | None = None,
    asr_model: str | None = None,
    asr_task: str | None = None,
    diarization_disabled: bool = False,
    diarization_engine: str | None = None,
    diarization_execution: str | None = None,
    diarization_merge: str | None = None,
    asr_routing: str | None = None,
    word_timing: str | None = None,
    asr_warnings: list[str] | None = None,
    embed_window_rule: str | None = None,
) -> None:
    """Update media file with transcription completion metadata.

    Args:
        db: Database session
        file_id: Media file ID
        segments: List of transcript segments
        language: Detected language
        whisper_model: Whisper model used for transcription
        diarization_model: Diarization model used
        diarization_provider: Diarization engine that ACTUALLY served the request
            ("native" or "pyannote"), resolved after any fallback (issue #706) —
            not the configured backend.
        embedding_mode: Speaker embedding mode ("v3" or "v4")
        asr_provider: Name of the ASR provider that ran the transcription (e.g. "deepgram")
        asr_model: Model name used by the ASR provider (e.g. "nova-3")
        asr_task: The task the recogniser ran, ``transcribe`` or ``translate`` (the engine's
            echo, or what the cloud provider was asked); ``None`` leaves the column alone.
        diarization_engine: The plan's speaker detector, for the provenance record.
        diarization_execution: How the plan ran it (``inline_local`` / ``inline_asr`` /
            ``parallel_cloud``; a post stage records its own).
        diarization_merge: The plan's merge granularity (``word`` / ``segment``).
        diarization_disabled: True when speaker detection was switched off for this run.
        asr_routing: How the recogniser was chosen, for the provenance record.
        word_timing: Where the word timings came from, for the provenance record.
        asr_warnings: Warnings the recogniser raised, recorded on the file.
        embed_window_rule: The rule that picked the voiceprint embedding windows.
    """
    media_file = get_refreshed_object(db, MediaFile, file_id)
    if not media_file:
        logger.error(f"Media file with ID {file_id} not found when updating transcription status")
        return

    # `duration` is the MEDIA length the preprocess stage probed from the container,
    # and it is never replaced here when known (issue #969). It used to be overwritten
    # with the transcript's speech extent — the last segment's end — which drops any
    # trailing silence, music or applause: an 11.5 s file stored 9.0 s. That shrank the
    # gallery badge, mis-bucketed the duration filter, inflated talk-time shares, broke
    # youtube_metadata_backfill's match-by-duration, and under-reported the duration
    # the completion hook hands to metered deployments.
    #
    # Speech extent is only a last resort for a file whose container duration could
    # not be read. It is max(end), not `segments[-1]["end"]`, because overlap marking,
    # boundary resegmentation and the cloud-ASR adapters can reorder segments; and a
    # file with no segments never gets 0.0 written over it (issue #455).
    if not media_file.duration:
        speech_extent = max((segment["end"] for segment in segments), default=None)
        if speech_extent is not None:
            media_file.duration = speech_extent
            media_file.duration_source = DurationSource.TRANSCRIPT_EXTENT.value
    # The ONE place `media_file.language` is assigned by the pipeline, so it is the last
    # boundary before the column every redaction/chat/search reader keys on (issue #545).
    # `ASRResult` already normalizes the cloud providers' output; this also covers the local
    # WhisperX path, which reaches here as a bare string, and `finalize.py`'s `.get(..., "en")`
    # default. An unidentifiable value becomes NULL — never "en" — which is necessary but was
    # not, by itself, sufficient: storing NULL only stops this boundary from lying about the
    # language. `redaction/service.py::detect_and_store` still had to be taught to decline
    # running its English-hardcoded detectors when it reads that NULL back, and to record the
    # decline as an uncovered gap rather than credit itself — see that function's
    # `normalize_language(media.language) is None` branch for the other, load-bearing half.
    media_file.language = normalize_language(language)
    # Issue #824 (#664's item 3, corrected by the takedown_service helpers below):
    # a file quarantined or placed under legal hold while still transcribing must
    # not have its status/completed_at clobbered by this unrelated pipeline write.
    # The original fix here just skipped both writes outright, which left a file
    # stranded once a SECOND, unguarded writer (file_status.update_media_file_status)
    # clobbered QUARANTINED with PROCESSING/COMPLETED moments later -- release_file
    # only restores from pre_quarantine_status when status == QUARANTINED, so that
    # file was never releasable again. apply_processing_status records the real
    # verdict into pre_quarantine_status instead of skipping it, and
    # stamp_completion_time writes completed_at unless doing so would move an
    # ALREADY-set timestamp forward while the file is held (which would restart
    # the retention clock #664's sweep predicate is keyed on). Function-local
    # import: takedown_service pulls in app.auth.audit, and this module is
    # imported broadly across the pipeline.
    from app.services.takedown.takedown_service import apply_processing_status
    from app.services.takedown.takedown_service import stamp_completion_time

    apply_processing_status(media_file, FileStatus.COMPLETED)
    stamp_completion_time(media_file, datetime.datetime.now(datetime.UTC))

    # Store processing model info
    if whisper_model:
        media_file.whisper_model = whisper_model
    if diarization_model:
        media_file.diarization_model = diarization_model
    if diarization_provider is not None and hasattr(media_file, "diarization_provider"):
        media_file.diarization_provider = diarization_provider
    if embedding_mode:
        media_file.embedding_mode = embedding_mode

    # Store ASR provider metadata when available
    if asr_provider is not None and hasattr(media_file, "asr_provider"):
        media_file.asr_provider = asr_provider
    if asr_model is not None and hasattr(media_file, "asr_model"):
        media_file.asr_model = asr_model
    if asr_task is not None:
        media_file.asr_task = asr_task

    # Record diarization disabled state
    if hasattr(media_file, "diarization_disabled"):
        media_file.diarization_disabled = diarization_disabled

    record_transcription_run(
        db,
        file_id,
        asr_provider=asr_provider,
        asr_model=asr_model,
        diarization_provider=diarization_provider,
        diarization_model=diarization_model,
        diarization_disabled=diarization_disabled,
        diarization_engine=diarization_engine,
        diarization_execution=diarization_execution,
        diarization_merge=diarization_merge,
        asr_routing=asr_routing,
        word_timing=word_timing,
        asr_warnings=asr_warnings,
        embed_window_rule=embed_window_rule,
    )
    db.commit()
    logger.info(f"Updated media file {file_id} transcription status")


def generate_full_transcript(segments: list[dict[str, Any]]) -> str:
    """Generate full transcript text from segments.

    Args:
        segments: List of transcript segments

    Returns:
        Full transcript as a single string
    """
    return " ".join([segment["text"] for segment in segments])


def get_unique_speaker_names(segments: list[dict[str, Any]]) -> list[str]:
    """Extract unique speaker names from segments.

    Args:
        segments: List of transcript segments

    Returns:
        Unique speaker names, **sorted** (issue #455).

    Sorted, not ``list(set(...))``: Python randomises string hashing per process
    unless ``PYTHONHASHSEED`` is pinned (it is not, anywhere), so set order
    differed in every worker. This list is written into the OpenSearch document,
    so re-indexing an unchanged file yielded a different document each time —
    the same class as issue #433, where a non-total sort order moved chunk
    boundaries.
    """
    return sorted({segment["speaker"] for segment in segments})
