"""
LLM-powered speaker identification task.

Provides speaker name suggestions based on conversation context, metadata,
and cross-reference analysis. Predictions are stored as suggestions for
manual user verification -- they are NOT auto-applied.

**Three phases, and the split is load-bearing.** The DB session is open only for
the two short DB-only phases (read the transcript/speakers/metadata, write the
suggestions) and is **closed** across the LLM ``identify_speakers`` call. Before
the split one ``session_scope`` wrapped the whole body, so a full
``transcript_segment`` SELECT plus a ``speaker`` SELECT sat in an open
transaction for the entire provider round trip — holding ACCESS SHARE (which
queues every ``ALTER TABLE``, i.e. any Alembic upgrade), pinning the vacuum
horizon on the largest table in the product, and consuming a pool connection.
See ``app/tasks/CLAUDE.md`` ("The session-lifetime rule").
"""

import logging
from typing import Any

from celery.exceptions import Retry
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.core.celery import celery_app
from app.core.enums import LLMTask
from app.core.enums import PostProcessingTask
from app.core.languages import DEFAULT_LLM_OUTPUT_LANGUAGE
from app.core.queues import NLPPriority
from app.core.task_policy import OneShotTask
from app.db.session_utils import session_scope
from app.models.speaker import Speaker
from app.models.speaker import SpeakerProfile
from app.models.transcript_segment import TranscriptSegment
from app.services.access.permission_service import org_scope_pred
from app.services.accounts.user_settings_helpers import get_user_llm_output_language
from app.services.files.file_provenance import llm_facts
from app.services.files.file_provenance import record_stage
from app.services.files.post_processing_status import tracks_post_processing
from app.services.llm.llm_budget import refusal_of
from app.services.llm.llm_service import LLMConfigurationError
from app.services.llm.llm_service import LLMService
from app.services.llm.llm_usage import llm_usage_run
from app.services.redaction.llm_guard import RedactionNotReadyError
from app.services.redaction.llm_guard import defer_for_redaction
from app.services.redaction.llm_guard import ensure_prepared_for
from app.services.redaction.llm_guard import planned_llm_egress
from app.services.redaction.llm_guard import resolve_llm_masking
from app.services.speakers.metadata_speaker_extractor import MetadataSpeakerExtractor
from app.services.speakers.metadata_speaker_extractor import build_cross_reference_context
from app.services.speakers.metadata_speaker_extractor import cross_reference_attributes
from app.services.transcripts.transcript_builders import build_full_transcript
from app.services.transcripts.transcript_builders import build_speaker_segments
from app.utils.speaker_identity_detail import llm_detail
from app.utils.speaker_identity_source import record_suggestion
from app.utils.task_utils import task_error_text

logger = logging.getLogger(__name__)

#: The Celery task name this module registers (`identify_speakers_llm_task`), recorded as the
#: origin task of an LLM suggestion; the same string the task monitor shows.
SPEAKER_ID_ORIGIN_TASK = "ai.identify_speakers"


def _get_known_speakers(
    db: Session, user_id: int, organization_id: int | None
) -> list[dict[str, Any]]:
    """Get the user's speaker profiles in the file's tenant.

    The names go to the LLM provider, so only the tenant of the file being identified
    contributes: an organization file lists that organization's profiles, a personal file
    (``organization_id`` None) the user's org-less ones.
    """
    profiles = (
        db.query(SpeakerProfile)
        .filter(
            SpeakerProfile.user_id == user_id,
            org_scope_pred(SpeakerProfile.organization_id, organization_id),
        )
        .all()
    )
    return [
        {
            "name": profile.name,
            "description": profile.description or "No description available",
            "uuid": profile.uuid,
        }
        for profile in profiles
    ]


def _build_metadata_context(media_file) -> str:
    """Build metadata context from MediaFile for LLM speaker identification.

    Extracts useful contextual information (title, author, description, tags)
    that can help the LLM identify speakers more accurately. Also runs
    structured metadata speaker extraction to produce name hints with roles.
    """
    context_parts = []

    # Run structured metadata extraction for speaker hints
    try:
        extractor = MetadataSpeakerExtractor()
        metadata = {
            "title": media_file.title,
            "author": media_file.author,
            "description": media_file.description,
            "source_url": media_file.source_url,
            "metadata_raw": media_file.metadata_raw,
        }
        extraction_result = extractor.extract(metadata)
        structured_hints = extraction_result.to_structured_context()
        if structured_hints:
            context_parts.append(structured_hints)
            logger.info(
                f"Extracted {len(extraction_result.hints)} speaker hints from metadata "
                f"(format: {extraction_result.content_format})"
            )
    except Exception as e:  # advisory hints only; the LLM call proceeds without them
        logger.warning(f"Metadata speaker extraction failed: {e}", exc_info=True)

    # Original flat metadata context
    if media_file.title:
        context_parts.append(f"File Title: {media_file.title}")

    if media_file.author:
        context_parts.append(f"Creator/Author: {media_file.author}")

    if media_file.description:
        desc = media_file.description
        if len(desc) > 500:
            desc = desc[:500] + "..."
        context_parts.append(f"Description: {desc}")

    if media_file.source_url:
        context_parts.append(f"Source: {media_file.source_url}")

    if media_file.metadata_raw and isinstance(media_file.metadata_raw, dict):
        metadata = media_file.metadata_raw

        tags = metadata.get("tags")
        if isinstance(tags, list) and tags:
            context_parts.append(f"Tags: {', '.join(str(t) for t in tags[:10])}")
        elif isinstance(tags, str) and tags:
            context_parts.append(f"Tags: {tags[:200]}")

        categories = metadata.get("categories")
        if isinstance(categories, list) and categories:
            context_parts.append(f"Categories: {', '.join(str(c) for c in categories[:10])}")

        uploader = metadata.get("uploader")
        if uploader:
            context_parts.append(f"Channel: {str(uploader)[:100]}")

    return "\n".join(context_parts) if context_parts else ""


def _store_metadata_hints_as_suggestions(db: Session, file_id: int, media_file) -> None:
    """Extract speaker name hints from file metadata and store them for immediate display.

    These hints appear in the UI within seconds of transcription completing,
    before the LLM speaker identification task runs.

    Args:
        db: Active database session.
        file_id: Database ID of the media file.
        media_file: MediaFile ORM object to extract metadata from.
    """
    try:
        extractor = MetadataSpeakerExtractor()
        result = extractor.extract(
            {
                "title": media_file.title,
                "author": media_file.author,
                "description": media_file.description,
                "source_url": media_file.source_url,
                "metadata_raw": media_file.metadata_raw,
            }
        )

        if not result.hints:
            return

        # Store all hints in each speaker's attribute_confidence JSONB.
        # Format: {"metadata_hints": [{"name": "Joe Rogan", "role": "host",
        #          "confidence": 0.80, "source": "title"}, ...]}
        speakers = db.query(Speaker).filter(Speaker.media_file_id == file_id).all()
        if not speakers:
            return

        hints_data = [
            {
                "name": h.name,
                "role": h.role,
                "confidence": round(h.confidence, 3),
                "source": h.source,
            }
            for h in result.hints
            if h.confidence >= 0.5  # only include reasonably confident hints
        ]

        if not hints_data:
            return

        for speaker in speakers:
            existing: dict[str, Any] = dict(speaker.attribute_confidence or {})
            existing["metadata_hints"] = hints_data
            speaker.attribute_confidence = existing
            flag_modified(speaker, "attribute_confidence")

        db.flush()
        logger.info(
            f"Stored {len(hints_data)} metadata hints for {len(speakers)} speakers "
            f"in file {file_id}"
        )

    except SQLAlchemyError as e:
        logger.warning(f"Metadata hint storage skipped: {e}", exc_info=True)


def _store_alignment_results(db: Session, file_id: int, cross_refs: list[dict]) -> None:
    """Store cross-reference alignment results in speaker attribute_confidence for frontend display.

    Args:
        db: Active database session.
        file_id: Database ID of the media file.
        cross_refs: List of cross-reference dicts produced by cross_reference_attributes().
    """
    try:
        # Group by speaker_label, keep best alignment (match > mismatch > unknown)
        best_per_speaker: dict[str, dict] = {}
        for ref in cross_refs:
            label = ref.get("speaker_label", "")
            alignment = ref.get("alignment", "unknown")
            if alignment == "unknown":
                continue
            existing = best_per_speaker.get(label)
            # Prefer match over mismatch
            if existing is None or alignment == "match":
                best_per_speaker[label] = ref

        if not best_per_speaker:
            return

        speakers = db.query(Speaker).filter(Speaker.media_file_id == file_id).all()
        speaker_map: dict[str, Speaker] = {str(s.name): s for s in speakers}

        for label, ref in best_per_speaker.items():
            spk = speaker_map.get(label)
            if not spk:
                continue
            existing_conf: dict[str, Any] = dict(spk.attribute_confidence or {})
            existing_conf["alignment"] = ref["alignment"]
            existing_conf["alignment_hint"] = ref["hint_name"]
            spk.attribute_confidence = existing_conf
            flag_modified(spk, "attribute_confidence")

        db.flush()
        logger.info(
            f"Stored alignment results for {len(best_per_speaker)} speakers in file {file_id}"
        )
    except SQLAlchemyError as e:
        logger.warning(f"Alignment storage skipped: {e}", exc_info=True)


def _create_llm_service(user_id: int | None) -> LLMService | None:
    """Create LLM service based on user settings or system defaults.

    Returns None when no provider is configured — a deployment choice, not a
    failure, so the caller skips quietly instead of logging an error per file.
    """
    if user_id:
        try:
            return LLMService.create_from_user_settings(user_id, task=LLMTask.SPEAKER_SUGGESTIONS)
        except LLMConfigurationError as unusable:
            # Active-but-broken config: skip, never substitute the system provider.
            logger.warning("Skipping speaker identification for user %s: %s", user_id, unusable)
            return None
    return LLMService.create_from_system_settings()


def _run_llm_identification(
    llm_service: LLMService,
    full_transcript: str,
    speaker_segments: list[dict[str, Any]],
    known_speakers: list[dict[str, Any]],
    output_language: str = "en",
    metadata_context: str = "",
) -> dict[str, Any]:
    """Run LLM speaker identification and return predictions."""
    try:
        if hasattr(llm_service, "identify_speakers"):
            return llm_service.identify_speakers(
                transcript=full_transcript,
                speaker_segments=speaker_segments,
                known_speakers=known_speakers,
                output_language=output_language,
                metadata_context=metadata_context,
            )
        logger.warning("Speaker identification not implemented - skipping")
        return {"speaker_predictions": [], "error": "Feature not implemented"}
    finally:
        llm_service.close()


def _store_speaker_predictions(
    file_id: int, predictions: dict[str, Any], provenance: dict[str, Any] | None = None
) -> None:
    """Store speaker predictions as suggestions in speaker records.

    Opens its **own** short session: the caller has just returned from the LLM
    provider and deliberately holds none.

    An LLM prediction is ONLY a suggestion (owner decision 2026-10-12): it is
    stored with ``suggestion_source="llm_analysis"``, which
    ``canonical_speaker_label`` never promotes to the speaker's name, so it does
    not move the chunk-plane label however confident it is. The human verifies
    it in the suggestion UI, and that write sets ``display_name``. For the same
    reason a speaker already carrying a voiceprint-match suggestion is skipped:
    overwriting it with a guess would replace evidence about the voice (which
    IS the canonical label) with a suggestion (which is not). Every prediction is
    still recorded on a tracker keyed by this ONE file and flushed after the
    explicit commit, so the label is reconciled if the rule above ever changes
    what a write moves.
    """
    from app.services.privacy.redact_view import canonical_speaker_label_for_row
    from app.services.speakers.speaker_identity_rules import blocked_profile_names
    from app.services.speakers.speaker_rename_tracker import SpeakerRenameTracker
    from app.utils.speaker_name_rules import is_embedding_suggestion_source

    tracker = SpeakerRenameTracker()
    with session_scope() as db:
        for prediction in predictions.get("speaker_predictions", []):
            speaker_label = prediction.get("speaker_label")
            predicted_name = prediction.get("predicted_name")
            confidence = prediction.get("confidence", 0.0)

            if confidence < 0.5:
                continue

            speaker = (
                db.query(Speaker)
                .filter(Speaker.media_file_id == file_id, Speaker.name == speaker_label)
                .first()
            )

            # A confident suggestion moves the canonical label, so a name the user
            # unassigned this speaker from must not come back this way (issue #1233).
            if (
                speaker
                and str(predicted_name or "").casefold()
                in blocked_profile_names(db, [int(speaker.id)])[int(speaker.id)]
            ):
                continue

            if (
                speaker
                and speaker.suggested_name
                and is_embedding_suggestion_source(speaker.suggestion_source)
            ):
                continue

            if speaker:
                before = canonical_speaker_label_for_row(speaker)
                record_suggestion(
                    speaker,
                    source="llm_analysis",
                    name=predicted_name,
                    confidence=confidence,
                    detail=llm_detail(
                        provider=(provenance or {}).get("provider"),
                        model=(provenance or {}).get("model"),
                        confidence=confidence,
                        origin_task=SPEAKER_ID_ORIGIN_TASK,
                    ),
                )
                tracker.record(file_id, before, canonical_speaker_label_for_row(speaker))

        if provenance:
            record_stage(db, file_id, "speaker_names", **provenance)

        # Commit explicitly (rather than relying on session_scope's exit-time
        # commit) so the tracker can flush — dispatch after commit, never
        # before — while this session is still open to resolve the file UUID.
        db.commit()
        tracker.flush(db)


def _gender_cross_reference_context(
    db: Session,
    file_id: int,
    media_file,
    speaker_segments: list[dict[str, Any]],
) -> str:
    """Build the voice/name gender cross-reference block, or "" when it must not exist.

    Pure DB + regex work, so it belongs in the read phase; it also *writes* alignment results
    back to ``speaker.attribute_confidence`` for the UI. All of it is gender inference (the
    stored voice verdict and a first-name guess compared with it), so it runs only when gender
    inference is permitted for the file's owner and organization (issue #1280), read fresh here
    from the file's own row. While it is off the stored verdicts are hidden, not deleted, and
    nothing is derived from them.

    The block is returned separately and NOT folded into the prompt here: whether it may leave
    the machine depends on the provider that will receive it, which is only known once the
    provider call is made. See :func:`_with_gender_context`.
    """
    from app.services.speakers.speaker_attribute_settings import (
        resolve_speaker_attribute_flags_for_file,
    )

    try:
        if not resolve_speaker_attribute_flags_for_file(db, file_id).gender_prediction_allowed:
            logger.info(
                "Gender cross-reference skipped for file %s: gender inference is off", file_id
            )
            return ""
        speakers_with_attrs = (
            db.query(Speaker)
            .filter(
                Speaker.media_file_id == file_id,
                Speaker.predicted_gender.isnot(None),
            )
            .all()
        )
        if not speakers_with_attrs:
            return ""

        speaker_attrs = {
            str(s.name): {
                "predicted_gender": s.predicted_gender,
                "predicted_age_range": s.predicted_age_range,
            }
            for s in speakers_with_attrs
        }
        extractor = MetadataSpeakerExtractor()
        extraction = extractor.extract(
            {
                "title": media_file.title,
                "author": media_file.author,
                "description": media_file.description,
                "metadata_raw": media_file.metadata_raw,
            }
        )
        cross_refs = cross_reference_attributes(extraction.hints, speaker_attrs, speaker_segments)
        xref_context = build_cross_reference_context(cross_refs)
        if cross_refs:
            logger.info(f"Built {len(cross_refs)} gender cross-references")
        # Store alignment results in speaker attribute_confidence for frontend display
        if cross_refs:
            _store_alignment_results(db, file_id, cross_refs)
        return xref_context
    except Exception as e:  # advisory context only; the LLM call proceeds without it
        logger.warning(f"Cross-reference enrichment skipped: {e}", exc_info=True)
        return ""


def _with_gender_context(metadata_context: str, gender_context: str, llm_config: object) -> str:
    """Append the gender cross-reference to the prompt context only for a LOCAL provider.

    A remote provider is a third party: sending it "voice: female 92%" is a data-egress event
    for an inferred biometric attribute, so it never receives it (issue #1280, D7). The
    classification is :func:`app.services.redaction.llm_guard.is_local_provider`, the same
    seam the redaction policy uses, and it fails closed: any ambiguity reads as remote.
    """
    if not gender_context:
        return metadata_context
    from app.services.redaction.llm_guard import is_local_provider

    if not is_local_provider(llm_config):
        logger.info("Gender cross-reference withheld: the speaker-ID LLM provider is not local")
        return metadata_context
    return f"{metadata_context}\n\n{gender_context}"


def _load_identification_inputs(file_uuid: str, task_id: str) -> dict[str, Any]:
    """Phase 1 — read everything the LLM phase needs, then release the session.

    Returns **plain data only**; no ORM instance escapes, because one that did
    would lazy-load during the provider call and silently reopen a transaction.
    ``{"early_result": ...}`` means the task is done (no speakers to identify).

    Raises:
        ValueError: File or transcript missing, or the redaction policy could not
            be resolved (fail closed).
        RedactionNotReadyError: Detection has not cached spans yet.
    """
    from sqlalchemy.orm import joinedload

    from app.services.access.uuid_helpers import get_file_by_uuid
    from app.services.jobs.task_status import create_task_record
    from app.services.jobs.task_status import update_task_status

    with session_scope() as db:
        media_file = get_file_by_uuid(db, file_uuid)
        if not media_file:
            raise ValueError(f"Media file with UUID {file_uuid} not found")

        file_id = int(media_file.id)
        user_id = int(media_file.user_id)

        create_task_record(db, task_id, user_id, file_id, "speaker_identification")
        update_task_status(db, task_id, "in_progress", progress=0.1)

        # Store metadata hints immediately so they appear in the UI before the LLM call
        _store_metadata_hints_as_suggestions(db, file_id, media_file)
        try:
            db.commit()
        except SQLAlchemyError as e:
            logger.warning(f"Metadata hints commit skipped: {e}", exc_info=True)
            db.rollback()

        # ``joinedload`` rather than a lazy load per row: the transcript builders
        # read ``segment.speaker`` for every segment.
        transcript_segments = (
            db.query(TranscriptSegment)
            .options(joinedload(TranscriptSegment.speaker))
            .filter(TranscriptSegment.media_file_id == file_id)
            .order_by(
                TranscriptSegment.start_time,
                TranscriptSegment.end_time,
                TranscriptSegment.id,
            )
            .all()
        )

        if not transcript_segments:
            raise ValueError(f"No transcript segments found for file {file_id}")

        speaker_count = db.query(Speaker.id).filter(Speaker.media_file_id == file_id).count()
        if not speaker_count:
            logger.info(f"No speakers found for file {file_id}, skipping LLM identification")
            update_task_status(db, task_id, "completed", progress=1.0, completed=True)
            return {
                "early_result": {"status": "skipped", "message": "No speakers to identify"},
            }

        # Redact PII/profanity before the transcript leaves for the LLM
        # provider, exactly as the summarization task does. This path used to
        # pass no config at all, so `redact_before_llm` (and the admin
        # `force_redact_before_llm` floor) had no effect on speaker
        # identification. Defer if spans aren't cached; fail closed if the
        # policy cannot be resolved at all.
        # Keyed by WHERE the text goes: a remote provider gets the remote-LLM floor (D1).
        llm_egress = planned_llm_egress(db, user_id, task=LLMTask.SPEAKER_SUGGESTIONS)
        try:
            redaction_cfg = resolve_llm_masking(db, media_file, egress=llm_egress)
        except RedactionNotReadyError:
            # ``defer_for_redaction`` needs the bound task and must not run with
            # this session open — the caller handles it.
            raise
        except Exception as _redact_err:
            logger.exception(
                "Could not resolve the redaction policy; aborting speaker identification "
                "rather than sending a possibly unredacted transcript to an external provider"
            )
            raise ValueError(
                "Redaction policy unavailable; speaker identification aborted to avoid "
                "sending unredacted content to an external provider"
            ) from _redact_err

        # Masking + formatting is pure CPU over rows already fetched, but it
        # reads ``segment.speaker``/``segment.words``, so it stays in the scope.
        # What leaves is a string and a list of dicts.
        full_transcript = build_full_transcript(transcript_segments, redaction_cfg)
        speaker_segments = build_speaker_segments(transcript_segments, redaction_cfg=redaction_cfg)
        known_speakers = _get_known_speakers(db, user_id, media_file.organization_id)
        metadata_context = _build_metadata_context(media_file)
        if metadata_context:
            logger.info(f"Built metadata context for speaker ID ({len(metadata_context)} chars)")

        gender_context = _gender_cross_reference_context(db, file_id, media_file, speaker_segments)

        output_language = (
            get_user_llm_output_language(db, user_id) if user_id else DEFAULT_LLM_OUTPUT_LANGUAGE
        )

        update_task_status(db, task_id, "in_progress", progress=0.5)

    return {
        "file_id": file_id,
        "user_id": user_id,
        "full_transcript": full_transcript,
        "speaker_segments": speaker_segments,
        "known_speakers": known_speakers,
        "metadata_context": metadata_context,
        "gender_context": gender_context,
        "output_language": output_language,
        "llm_egress": llm_egress,
    }


def _mark_identification_failed(task_id: str, error_msg: str) -> None:
    """Record the failure in its own short session."""
    from app.services.jobs.task_status import update_task_status

    try:
        with session_scope() as db:
            update_task_status(db, task_id, "failed", error_message=error_msg, completed=True)
    except SQLAlchemyError:
        logger.exception("Could not record speaker-identification failure")


@celery_app.task(
    bind=True, name="ai.identify_speakers", base=OneShotTask, priority=NLPPriority.USER_TRIGGERED
)
@tracks_post_processing(PostProcessingTask.SPEAKER_IDENTIFICATION, file_param="file_uuid")
def identify_speakers_llm_task(self, file_uuid: str):
    """
    Use LLM to provide speaker identification suggestions

    This task provides suggestions to help users identify speakers manually.
    The predictions are NOT automatically applied to the transcript.

    Args:
        file_uuid: UUID of the MediaFile
    """
    from app.legal.processing_gate import refusal_for_file
    from app.legal.processing_gate import skipped_result
    from app.services.jobs.task_status import update_task_status

    task_id = self.request.id
    file_id = None

    # The legal processing gate (backstop): LLM speaker identification processes the file.
    refusal = refusal_for_file(file_uuid=file_uuid)
    if refusal is not None:
        logger.info(f"Speaker identification of {file_uuid} refused: {refusal.message}")
        return skipped_result(refusal)

    from app.tasks.holds.hold_skip import file_is_frozen
    from app.tasks.holds.hold_skip import skipped_for_hold

    # A held file's speaker suggestions are preserved as they were (legal-hold freeze).
    if file_is_frozen(file_uuid=file_uuid):
        return skipped_for_hold("identify_speakers_llm_task", file_uuid=file_uuid)

    try:
        # Phase 1 — read (DB session open, Postgres only).
        inputs = _load_identification_inputs(file_uuid, task_id)
        if "early_result" in inputs:
            return inputs["early_result"]

        file_id = inputs["file_id"]
        user_id = inputs["user_id"]

        # Phase 2 — the LLM call. NO DB session is held here.
        predictions = _generate_predictions(
            file_id,
            user_id,
            inputs["full_transcript"],
            inputs["speaker_segments"],
            inputs["known_speakers"],
            inputs["metadata_context"],
            inputs["output_language"],
            gender_context=inputs.get("gender_context", ""),
            llm_egress=inputs.get("llm_egress"),
        )

        if predictions is None:
            # No LLM configured: the metadata hints stored in phase 1 are all
            # this file gets. Same outcome shape as ai.extract_topics.
            with session_scope() as db:
                update_task_status(db, task_id, "completed", progress=1.0, completed=True)
            return {"status": "skipped", "reason": "LLM not configured", "file_id": file_id}

        if predictions.get("error"):
            # A provider fault or unusable reply is a failed run, not "succeeded with 0
            # suggestions": nothing would otherwise tell anyone to run it again.
            error_msg = str(predictions["error"])
            logger.error(f"Speaker identification for file {file_id} failed: {error_msg}")
            _mark_identification_failed(task_id, error_msg)
            return {
                "status": "error",
                "error_code": predictions.get("error_code", "llm_identification_failed"),
                "message": error_msg,
                "file_id": file_id,
            }

        # Phase 3 — write (short sessions, Postgres only).
        _store_speaker_predictions(file_id, predictions, predictions.pop("llm_provenance", None))
        with session_scope() as db:
            update_task_status(db, task_id, "completed", progress=1.0, completed=True)

        return {
            "status": "success",
            "file_id": file_id,
            "predictions_count": len(predictions.get("speaker_predictions", [])),
            "overall_confidence": predictions.get("overall_confidence", "unknown"),
        }

    except Retry:
        # Celery signals deferral with an exception that subclasses Exception, so
        # the broad handler below would "handle" it and mark the task failed.
        raise
    except RedactionNotReadyError as not_ready:
        try:
            defer_for_redaction(self, not_ready)
        except Retry:
            raise
        except Exception as fatal:
            logger.exception(f"Speaker identification cannot proceed for {file_uuid}")
            fatal_text = task_error_text(fatal)
            _mark_identification_failed(task_id, fatal_text)
            return {"status": "error", "message": fatal_text}
        raise  # unreachable — defer_for_redaction always raises
    except Exception as e:
        logger.exception(f"Error in speaker identification task for file {file_id}")
        error_msg = task_error_text(e)
        _mark_identification_failed(task_id, error_msg)
        return {"status": "error", "message": error_msg}


def _generate_predictions(
    file_id: int,
    user_id: int | None,
    full_transcript: str,
    speaker_segments: list[dict[str, Any]],
    known_speakers: list[dict[str, Any]],
    metadata_context: str = "",
    output_language: str = DEFAULT_LLM_OUTPUT_LANGUAGE,
    gender_context: str = "",
    llm_egress: str | None = None,
) -> dict[str, Any] | None:
    """Phase 2 — run the LLM. **No DB session is held here.**

    ``LLMService.create_from_user_settings`` opens and closes its own short
    session internally, which is the shape the rule asks for: a callee that needs
    the DB opens its own scope instead of borrowing one that then spans the
    provider round trip.

    Returns:
        The predictions, or None when no LLM provider is configured (the caller
        skips). A configured provider that fails still logs an error and returns
        empty predictions.

    Raises:
        SQLAlchemyError: the LLM settings could not be read. Outside the ``try`` so the
            task records a failure, not a success with no predictions.
        RedactionNotReadyError: the provider is remote but phase 1 masked for
            ``llm_egress`` local or none (``llm_guard.ensure_prepared_for``); the task
            defers and the next attempt re-prepares.
    """
    llm_service = _create_llm_service(user_id)
    if llm_service is None:
        logger.info(
            f"LLM not configured for user {user_id}, skipping speaker identification "
            f"for file {file_id}"
        )
        return None
    try:
        # Phase 1 masked for ``llm_egress``; text prepared for a local model never goes remote.
        ensure_prepared_for(llm_egress, llm_service.config, file_id=file_id)
    except RedactionNotReadyError:
        llm_service.close()
        raise

    try:
        logger.info(f"Starting LLM speaker identification for file {file_id}")
        logger.info(f"Using LLM output language: {output_language}")

        provenance = llm_facts(llm_service.config)
        with llm_usage_run("speaker_id", file_id=file_id):
            predictions = _run_llm_identification(
                llm_service,
                full_transcript,
                speaker_segments,
                known_speakers,
                output_language,
                _with_gender_context(metadata_context, gender_context, llm_service.config),
            )
        if not predictions.get("error"):
            predictions["llm_provenance"] = provenance

        logger.info(
            f"Generated {len(predictions.get('speaker_predictions', []))} speaker predictions"
        )
        return predictions

    except Exception as e:
        refusal = refusal_of(e)
        if refusal is not None:
            # Refused by the token limits before anything was sent: recorded with its code.
            logger.warning(f"Speaker identification for file {file_id} refused: {refusal.code}")
            return {"speaker_predictions": [], "error": refusal.code, "error_code": refusal.code}
        logger.error(f"LLM speaker identification failed: {type(e).__name__}: {e}")
        logger.error("Full traceback:", exc_info=True)
        return {
            "speaker_predictions": [],
            "error": f"LLM identification failed ({type(e).__name__})",
        }
