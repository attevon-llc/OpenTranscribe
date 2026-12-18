"""Critical-path result processing: segments -> speakers -> database.

Boundary smoothing is applied at the ``finalize_segments()`` chokepoint
here (issue #193); see ``app/services/diarization/CLAUDE.md``.
"""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

from sqlalchemy.exc import SQLAlchemyError

from app.core import local_asr_catalog
from app.core import stage_timing
from app.core.enums import TranscriptionStage
from app.core.env import env_bool
from app.db.session_utils import session_scope
from app.services.jobs.task_status import update_task_status
from app.services.notifications.transcription_notifications import send_progress_notification
from app.services.notifications.transcription_notifications import (
    send_transcript_ready_notification,
)
from app.services.privacy.gates import voiceprints_allowed

from .context import TranscriptionContext
from .context import plan_of
from .embeddings import _should_use_native_embeddings
from .speaker_processor import apply_sidecar_gender_for_user
from .speaker_processor import create_speaker_mapping
from .speaker_processor import extract_unique_speakers
from .speaker_processor import mark_overlapping_segments
from .speaker_processor import process_segments_with_speakers
from .storage import save_transcript_segments
from .storage import update_media_file_transcription_status

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


#: What a garbage token is replaced with, in BOTH the text and the word array.
#: One constant so the two can never drift apart (issue #456).
GARBAGE_PLACEHOLDER = "[background noise]"


def clean_garbage_words(segments: list, max_word_length: int = 50) -> tuple[list, int]:
    """
    Clean garbage words from transcript segments.

    Garbage words are very long continuous strings (no spaces) that typically result from
    WhisperX misinterpreting background noise (fans, static, rumbling) as speech.

    Args:
        segments: List of transcript segments with 'text' field
        max_word_length: Maximum word length threshold (words longer are replaced)

    Returns:
        Tuple of (cleaned segments, count of garbage words replaced)
    """
    garbage_count = 0
    cleaned_segments = []

    def _is_garbage(token: str) -> bool:
        """One rule, applied to both the text and the word array.

        The `" " not in token` clause this replaced was dead: tokens came from
        `text.split()`, which splits on whitespace, so it could never be False.
        """
        return len(token) > max_word_length

    for segment in segments:
        text = segment.get("text", "")
        words = text.split()
        cleaned_words = []
        replaced_here = 0

        for word in words:
            if _is_garbage(word):
                cleaned_words.append(GARBAGE_PLACEHOLDER)
                replaced_here += 1
                logger.debug(f"Replaced garbage word ({len(word)} chars): {word[:30]}...")
            else:
                cleaned_words.append(word)

        garbage_count += replaced_here

        # Shallow copy is deliberate, but `words` must NOT be shared: the caller
        # keeps using `result["segments"]` for embeddings and indexing, so
        # rewriting the list in place would mutate their data too (issue #456).
        cleaned_segment = segment.copy()

        if replaced_here:
            cleaned_segment["text"] = " ".join(cleaned_words)

            # The word array is persisted ALONGSIDE the text (storage.py) and is
            # what the UI renders for click-to-seek. Cleaning only the text left
            # the raw artefact visible in the view users interact with most.
            #
            # A NEW list, never an in-place rewrite: the caller keeps using
            # `result["segments"]` for embeddings and indexing, and `segment.copy()`
            # is shallow, so mutating it would change their data too.
            word_entries = segment.get("words")
            if isinstance(word_entries, list):
                cleaned_segment["words"] = [
                    {**entry, "word": GARBAGE_PLACEHOLDER}
                    if isinstance(entry, dict) and _is_garbage(str(entry.get("word", "")))
                    else entry
                    for entry in word_entries
                ]
        elif "text" not in cleaned_segment:
            # Preserve the pre-existing guarantee that `text` always exists: it is
            # persisted directly by storage.py, which would KeyError on a segment
            # that never had one. Only the REWRITE is now conditional, not the key.
            cleaned_segment["text"] = ""
        # Otherwise the segment is left EXACTLY as it came in. `" ".join(split())`
        # used to run unconditionally, which stripped Whisper's leading space,
        # collapsed internal whitespace and dropped newlines for every transcript
        # in the product — irreversibly, and even when nothing was replaced.

        cleaned_segments.append(cleaned_segment)

    return cleaned_segments, garbage_count


def apply_garbage_cleanup(db: Session, user_id: int, segments: list) -> tuple[list, int]:
    """Run garbage-word cleanup with the owner's effective setting.

    The setting is user pref > system default > constant
    (``system_settings_service.get_effective_garbage_cleanup_config``). Disabled returns the segments untouched.
    """
    from app.services.system import system_settings_service

    config = system_settings_service.get_effective_garbage_cleanup_config(db, user_id)
    if not config["garbage_cleanup_enabled"]:
        return segments, 0
    return clean_garbage_words(segments, config["max_word_length"])


def _centroids_for_chain(result: dict, file_id: int) -> tuple[dict | None, bool]:
    """The per-speaker centroids to carry down the chain, JSON-safe, and whether to match them.

    Nothing is carried when the privacy policy forbids voiceprints for the file. The job was
    already configured to return none, so reaching here with centroids means a stage that
    predates the switch, or a diarizer that ignored it: nothing downstream may see one.
    """
    native_embs = result.get("native_speaker_embeddings")
    if native_embs and not voiceprints_allowed(file_id):
        logger.info("Voiceprints are off by policy for file %s; dropping centroids", file_id)
        return None, False
    if not native_embs:
        return None, False
    return (
        {
            label: emb.tolist() if hasattr(emb, "tolist") else list(emb)
            for label, emb in native_embs.items()
        },
        _should_use_native_embeddings(result),
    )


@stage_timing.stage("finalize")
def _process_and_save_critical(
    ctx: TranscriptionContext,
    result: dict,
    preprocess_context: dict,
) -> dict:
    """Process speakers and save the transcript to DB. Returns chain context."""
    post_start = time.perf_counter()

    # Boundary smoothing (issue #193) → resegment → merge, via the shared chokepoint. A result
    # whose segments are already final (the engine's ``ASSIGNED`` transcript) skips it.
    from app.services.diarization.boundary_resolver import BoundarySmoothingConfig
    from app.services.diarization.segment_postprocess import finalize_segments

    send_progress_notification(
        ctx.user_id,
        ctx.file_id,
        0.68,
        "Processing speaker segments",
        stage=TranscriptionStage.FINALIZE,
    )
    pre_merge_count = len(result["segments"])
    if not result.get("segments_final"):
        with session_scope() as db:
            smoothing_cfg = BoundarySmoothingConfig.from_db_env(db)
        result["segments"] = finalize_segments(result["segments"], smoothing_cfg)
    post_merge_speakers = {s.get("speaker") for s in result["segments"] if s.get("speaker")}
    logger.info(
        "Segment processing: %d pre-merge → %d post-merge, speakers: %s (file %d)",
        pre_merge_count,
        len(result["segments"]),
        sorted(post_merge_speakers) if post_merge_speakers else "none",
        ctx.file_id,
    )
    unique_speakers = extract_unique_speakers(result["segments"])

    with session_scope() as db:
        speaker_mapping = create_speaker_mapping(db, ctx.user_id, ctx.file_id, unique_speakers)
        # The engine classified gender from the audio it had decoded for diarization, so the
        # answers are already here — writing them now saves the enrichment task from redoing
        # the same work on CPU.
        applied = apply_sidecar_gender_for_user(
            db, ctx.file_id, ctx.user_id, result.get("speaker_gender")
        )
        if applied:
            logger.info("Applied sidecar gender for %d speakers on file %d", applied, ctx.file_id)
        update_task_status(db, ctx.task_id, "in_progress", progress=0.72)

    processed_segments = process_segments_with_speakers(result["segments"], speaker_mapping)

    # Mark overlapping segments
    enable_overlap = env_bool("ENABLE_OVERLAP_DETECTION", True)
    overlap_info = result.get("overlap_info", {})
    overlap_regions = overlap_info.get("regions", [])
    if enable_overlap and overlap_regions:
        processed_segments = mark_overlapping_segments(processed_segments, overlap_regions)

    # Garbage cleanup
    with session_scope() as db:
        processed_segments, _ = apply_garbage_cleanup(db, ctx.user_id, processed_segments)

    # Save to database
    send_progress_notification(
        ctx.user_id,
        ctx.file_id,
        0.75,
        "Saving transcript to database",
        stage=TranscriptionStage.FINALIZE,
    )
    # The model the engine says it ran, never the deployment default: the default is not what a
    # per-file pick or a Parakeet file ran, and it made every such file read as a fallback.
    whisper_model = local_asr_catalog.ran_model_id(result.get("asr_model"))
    diarization_disabled = result.get("diarization_disabled", False)
    # The engine that ACTUALLY served diarization (issue #706): the engine path copies them from
    # the engine result's provenance (engine_client/mapping.py), never from configuration. The
    # cloud-ASR path sets them too, from the DiarizeResult (cloud_asr.py).
    #
    # ⚠️ Both are read WITHOUT a default, on purpose (issue #28). `diarization_model` used to
    # fall back to a hardcoded "pyannote/speaker-diarization-community-1" for the cloud-ASR
    # path, which had been dropping the keys on the floor. That string was right only by luck
    # — the local provider serves those exact weights — so any other diarization provider was
    # recorded under PyAnnote's name, next to a `diarization_provider` of NULL. Unknown must
    # stay unknown: `storage.py` skips a None, leaving the column NULL rather than asserting an
    # engine nobody verified.
    diarization_provider = None if diarization_disabled else result.get("diarization_provider")
    diarization_model = None if diarization_disabled else result.get("diarization_model")
    try:
        from app.services.embeddings.embedding_mode_service import EmbeddingModeService

        embedding_mode = EmbeddingModeService.get_current_mode()
    except SQLAlchemyError:
        logger.warning("Could not read the embedding mode; recording it as unknown", exc_info=True)
        embedding_mode = None

    # How the plan ran speaker detection, for the provenance record (#1229). A post stage
    # records its own when it runs; this covers the inline / parallel cells.
    diar_plan = plan_of(preprocess_context).diarization

    with session_scope() as db:
        save_transcript_segments(db, ctx.file_id, processed_segments)
        update_media_file_transcription_status(
            db,
            ctx.file_id,
            processed_segments,
            result.get("language", "en"),
            whisper_model=whisper_model,
            diarization_model=diarization_model,
            diarization_provider=diarization_provider,
            embedding_mode=embedding_mode,
            asr_provider=result.get("asr_provider"),
            asr_model=result.get("asr_model"),
            asr_task=result.get("asr_task"),
            diarization_disabled=diarization_disabled,
            diarization_engine=diar_plan.engine,
            diarization_execution=diar_plan.execution,
            diarization_merge=diar_plan.merge,
            asr_routing=result.get("asr_routing"),
            word_timing=result.get("word_timing"),
            asr_warnings=result.get("asr_warnings"),
            embed_window_rule=result.get("embed_window_rule"),
        )
        update_task_status(db, ctx.task_id, "in_progress", progress=0.78)

    # Segments are committed and readable now; everything after this is speaker matching,
    # indexing and enrichment. Let the reader open the transcript rather than wait it out.
    send_transcript_ready_notification(ctx.user_id, ctx.file_id)

    elapsed = time.perf_counter() - post_start
    logger.info(f"TIMING: critical path completed in {elapsed:.3f}s for file {ctx.file_id}")

    native_embeddings_serialized, use_native = _centroids_for_chain(result, ctx.file_id)

    return {
        "status": "success",
        "file_uuid": ctx.file_uuid,
        "file_id": ctx.file_id,
        "user_id": ctx.user_id,
        "task_id": ctx.task_id,
        "language": result.get("language", "en"),
        "segment_count": len(processed_segments),
        "speaker_mapping": speaker_mapping,
        "native_embeddings": native_embeddings_serialized,
        "use_native_embeddings": use_native,
        "asr_provider": result.get("asr_provider", "local"),
        "pipeline_plan": preprocess_context["pipeline_plan"],
        "diarization_disabled": result.get("diarization_disabled", False),
        "downstream_tasks": preprocess_context.get("downstream_tasks"),
        "audio_temp_path": preprocess_context.get("audio_temp_path"),
    }
