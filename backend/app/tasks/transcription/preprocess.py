"""CPU preprocessing task for the transcription pipeline.

Reads the container's metadata through the engine's probe and, for a pipeline the engine does
not decode itself, has the engine write the normalized audio.wav and stages it in MinIO temp
storage for the GPU worker.

Part of the 3-stage chain: preprocess (CPU) → transcribe (GPU) → postprocess (CPU)
"""

import logging
import os
import re
import shutil
import tempfile
import time
from typing import Any

import urllib3.exceptions
from kombu.exceptions import KombuError
from minio.error import MinioException
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

from app.core import stage_timing
from app.core.celery import celery_app
from app.core.enums import TranscriptionStage
from app.core.exceptions import StorageError
from app.core.queues import CPUPriority
from app.core.scratch_paths import engine_shared_volume_enabled
from app.core.scratch_paths import resolve_engine_shared_volume_path
from app.core.task_liveness import run_heartbeat
from app.db.session_utils import get_refreshed_object
from app.db.session_utils import session_scope
from app.models.media import MediaFile
from app.utils import benchmark_timing
from app.utils import scratch_volume
from app.utils.task_utils import update_task_status

from .audio_processor import write_wav
from .engine_routing import engine_decodes_media
from .metadata_extractor import update_media_file_metadata
from .notifications import send_progress_notification
from .probe_metadata import container_duration
from .probe_metadata import metadata_from_probe
from .probe_metadata import probe_source
from .run_ownership import superseded_result

#: What object storage raises: the MinIO client's own errors and urllib3's transport errors.
_STORAGE_ERRORS = (MinioException, urllib3.exceptions.HTTPError, OSError)

logger = logging.getLogger(__name__)


# Per process: the disabled handoff is a deployment fact, not a per-file event.
_handoff_disabled_logged = False


def _log_handoff_disabled_once() -> None:
    global _handoff_disabled_logged
    if _handoff_disabled_logged:
        return
    _handoff_disabled_logged = True
    logger.info(
        "Engine shared-volume WAV handoff is off (ENGINE_SHARED_VOLUME_ENABLED=false, or "
        "PIPELINE_SCRATCH_SHARED=false with it unset); GPU tasks will download audio from "
        "object storage"
    )


def stage_engine_shared_volume_wav(file_uuid: str, task_id: str, temp_audio_path: str) -> str:
    """Hand the preprocessed WAV to the engine's shared-volume namespace.

    Phase 1b Opt-3A: the GPU task mmap-loads this path (sub-second) instead of downloading
    from MinIO (~2-5 s). Falls back to MinIO (empty return) if the write fails.

    Issue #661 E2: ``upload_temp_audio`` (called by the caller just before this) already
    staged this exact WAV onto pipeline_scratch's ``<file_uuid>/`` namespace
    (``scratch_volume.write_audio``, itself ``os.link``-first). When that scratch copy exists,
    link FROM IT rather than copying from ``temp_audio_path`` again — both destinations now
    live on the same volume (``pipeline_scratch``), so ``os.link`` always succeeds and this
    handoff costs zero bytes instead of one full WAV copy (previously always a copy, because
    the two paths sat on different filesystems: a container-local /tmp and the
    ``transcription-temp`` volume).

    Two names, one inode. Blocks free only when BOTH names are gone:
    - ``cleanup_shared_volume_wav`` (audio_loader.py) unlinks THIS name (the ``engine/`` one)
      at the end of the GPU stage.
    - ``cleanup_temp_audio`` -> ``scratch_volume.cleanup`` rmtree's the ``<file_uuid>/``
      namespace only, once postprocess/rediarize are done with it — it cannot reach ``engine/``.
    Nothing mutates either name in place (write_audio/read_audio/cleanup are the only
    touchpoints), so the two lifetimes stay independent exactly as before this change; on
    tmpfs the shared inode means the handoff costs one WAV, not two.

    Returns the destination path, or "" when the handoff is disabled
    (``engine_shared_volume_enabled``, #1151) or on any failure (caller falls back to MinIO).
    """
    if not engine_shared_volume_enabled():
        _log_handoff_disabled_once()
        return ""
    try:
        # resolve_* not a bare env read: a stale .env value naming the removed
        # transcription-temp volume would be recreated container-local here, silently
        # degrading every job to the MinIO path (issue #661 E2 upgrade case).
        shared_vol = resolve_engine_shared_volume_path()
        os.makedirs(shared_vol, exist_ok=True)
        safe_task_id = re.sub(r"[^a-zA-Z0-9\-]", "_", task_id)
        wav_dest = os.path.join(shared_vol, f"{safe_task_id}.wav")
        if os.path.exists(wav_dest):
            os.unlink(wav_dest)

        scratch_src = scratch_volume.scratch_audio_path(file_uuid)
        if scratch_volume.is_scratch_available() and scratch_src.exists():
            try:
                os.link(str(scratch_src), wav_dest)
            except OSError:
                # Cross-filesystem (PIPELINE_SCRATCH_SHARED=false / multi-host layouts where
                # the scratch mount isn't actually shared with this dir) — copy instead.
                shutil.copy2(str(scratch_src), wav_dest)
        else:
            # Scratch unavailable — preserve pre-#661-E2 behaviour exactly: copy from the
            # container-local temp WAV.
            shutil.copy2(temp_audio_path, wav_dest)

        logger.info("Engine shared-volume WAV: %s (%d bytes)", wav_dest, os.path.getsize(wav_dest))
        return wav_dest
    except OSError:  # includes shutil.Error
        logger.warning("Shared-volume WAV write failed, GPU task will use MinIO", exc_info=True)
        return ""


@celery_app.task(
    bind=True,
    name="transcription.preprocess",
    priority=CPUPriority.PIPELINE_CRITICAL,
    acks_late=True,
    reject_on_worker_lost=True,
    max_retries=2,
    autoretry_for=(ConnectionError, TimeoutError, IOError),
    retry_backoff=True,
    retry_backoff_max=60,
    retry_jitter=True,
)
def preprocess_for_transcription(
    self: Any,
    file_uuid: str,
    task_id: str,
    pipeline_plan: dict,
    min_speakers: int | None = None,
    max_speakers: int | None = None,
    num_speakers: int | None = None,
    downstream_tasks: list[str] | None = None,
    source_language: str | None = None,
    translate_to_english: bool | None = None,
    whisper_model: str | None = None,
    engine_route: dict | None = None,
) -> dict:
    """Download media, extract audio, upload to MinIO temp for GPU worker.

    Returns context dict consumed by the GPU transcription task via Celery chain. The
    ``pipeline_plan`` computed at dispatch (``services/pipeline_plan``) rides along in it
    unchanged: every later stage reads what to run from there, never from a setting.
    """
    # issue #1020: a run recovery already replaced must not preprocess (and overwrite the
    # temp audio of) the file a second time. Its payload makes every later stage stand down.
    superseded = superseded_result(task_id, file_uuid, stage="Preprocess")
    if superseded is not None:
        return superseded

    # The run's lease, held for the whole stage like every other pipeline stage: without it a
    # worker killed mid-preprocess left the run reading as "queued" and its message stranded
    # in the broker for the visibility timeout (app/core/broker_orphans.py).
    with run_heartbeat(task_id), stage_timing.stage("preprocess", task_id=task_id):
        return _run_preprocess(
            file_uuid,
            task_id,
            pipeline_plan,
            min_speakers,
            max_speakers,
            num_speakers,
            downstream_tasks,
            source_language,
            translate_to_english,
            whisper_model,
            engine_route,
        )


def _run_preprocess(
    file_uuid: str,
    task_id: str,
    pipeline_plan: dict,
    min_speakers: int | None,
    max_speakers: int | None,
    num_speakers: int | None,
    downstream_tasks: list[str] | None,
    source_language: str | None,
    translate_to_english: bool | None,
    whisper_model: str | None,
    engine_route: dict | None = None,
) -> dict:
    """The preprocess stage body (see ``preprocess_for_transcription``)."""
    from app.services.minio_service import upload_temp_audio
    from app.services.uuid_helpers import get_file_by_uuid

    step_start = time.perf_counter()

    # Record task pickup time + cold-start status for queue-wait analysis.
    benchmark_timing.mark(task_id, "preprocess_task_prerun")
    benchmark_timing.mark_cold_start(task_id, "cpu")

    try:
        # Resolve file from DB
        with session_scope() as db:
            media_file = get_file_by_uuid(db, file_uuid)
            if not media_file:
                raise ValueError(f"Media file {file_uuid} not found")

            file_id = int(media_file.id)
            user_id = int(media_file.user_id)
            storage_path = str(media_file.storage_path)
            file_name = str(media_file.filename)
            content_type = str(media_file.content_type)
            audio_stream_index = media_file.audio_stream_index

            update_task_status(db, task_id, "in_progress", progress=0.05)

        send_progress_notification(
            user_id, file_id, 0.05, "Preparing media file", stage=TranscriptionStage.PREPARE
        )

        is_video = content_type.startswith("video/")

        # An engine that decodes the original itself (it reads the object by key) needs no
        # ffmpeg WAV and no staging: preprocess-lite. One without that capability reads only the
        # 16 kHz WAV staged on the shared volume, so preprocess still makes it. Metadata
        # extraction and the playback rendition are not the engine's and stay; the waveform task
        # never runs for the engine, which returns the peaks with the result.
        decode_here = engine_route is None or not engine_decodes_media()
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_audio_path = os.path.join(temp_dir, "audio.wav")

            _preprocess_media(
                storage_path,
                temp_audio_path,
                file_id,
                user_id,
                content_type,
                task_id,
                audio_stream_index,
                is_video=is_video,
                extract_audio=decode_here,
            )

            _dispatch_playback_rendition_if_needed(file_id, file_uuid, storage_path)

            audio_temp_path = ""
            local_wav_path = ""
            audio_size_mb = 0.0
            if decode_here:
                # Upload preprocessed audio to MinIO temp for GPU worker
                send_progress_notification(
                    user_id,
                    file_id,
                    0.18,
                    "Staging audio for transcription",
                    stage=TranscriptionStage.PREPARE,
                )
                audio_size_mb = os.path.getsize(temp_audio_path) / (1024 * 1024)
                with benchmark_timing.stage(task_id, "temp_upload"):
                    audio_temp_path = upload_temp_audio(file_uuid, temp_audio_path)

                # See stage_engine_shared_volume_wav's docstring for the link-vs-copy decision
                # and the two-names-one-inode lifetime contract (issue #661 E2).
                local_wav_path = stage_engine_shared_volume_wav(file_uuid, task_id, temp_audio_path)

                # Dispatch waveform generation in parallel with the GPU task.
                # Previously fired from upload.py, which forced a full re-download
                # of the original media (Phase 2 PR #3 fix). Now it consumes the
                # preprocessed 16 kHz WAV we've just staged — ~10x less I/O.
                # Only runs for files that don't already have waveform_data
                # (skips reprocess runs).
                if engine_route is None:
                    _dispatch_waveform_if_missing(
                        file_id, file_uuid, task_id, local_wav_path=local_wav_path
                    )

        with session_scope() as db:
            update_task_status(db, task_id, "in_progress", progress=0.20)

        elapsed = time.perf_counter() - step_start
        logger.info(
            f"TIMING: preprocess completed in {elapsed:.3f}s for file {file_id} "
            + (f"(audio: {audio_size_mb:.1f}MB)" if decode_here else "(engine decodes: lite)")
        )

        # Record preprocess end timestamp for inter-stage gap measurement
        benchmark_timing.mark(task_id, "preprocess_end")

        send_progress_notification(
            user_id,
            file_id,
            0.20,
            "Audio ready for transcription",
            stage=TranscriptionStage.PREPARE,
        )

        return {
            "file_uuid": file_uuid,
            "file_id": file_id,
            "user_id": user_id,
            "task_id": task_id,
            "audio_temp_path": audio_temp_path,
            "content_type": content_type,
            "file_name": file_name,
            "storage_path": storage_path,
            "min_speakers": min_speakers,
            "max_speakers": max_speakers,
            "num_speakers": num_speakers,
            "downstream_tasks": downstream_tasks,
            "source_language": source_language,
            "translate_to_english": translate_to_english,
            "pipeline_plan": pipeline_plan,
            "whisper_model": whisper_model,
            "local_wav_path": local_wav_path,
            "engine_route": engine_route,
        }

    except Exception as e:
        logger.exception(f"Preprocess failed for file {file_uuid}")
        cancelled = _mark_pipeline_error(file_uuid, task_id, str(e))
        if cancelled is not None:
            # issue #1163: the run was being cancelled, so this is a cancellation, not a
            # failure. Return (ack) the payload; the next stages forward it to finalize.
            return cancelled
        raise


def _preprocess_media(
    storage_path: str,
    temp_audio_path: str,
    file_id: int,
    user_id: int,
    content_type: str,
    task_id: str,
    audio_stream_index: int | None,
    *,
    is_video: bool,
    extract_audio: bool,
) -> None:
    """Read the metadata and, when asked, have the engine write the 16 kHz WAV.

    Both calls go to the engine against a presigned URL of the stored original, so the engine
    reads only the byte ranges it needs and nothing is downloaded here. They are independent, and
    run concurrently when both are wanted: the metadata read is best effort and already swallows
    its own failures, so only the WAV's failure propagates (pipeline-fatal).

    With ``extract_audio=False`` (the engine decodes the original itself) only the metadata is
    read.
    """
    from concurrent.futures import ThreadPoolExecutor

    from app.services.minio_service import get_internal_presigned_url

    if is_video:
        send_progress_notification(
            user_id, file_id, 0.08, "Extracting audio from video", stage=TranscriptionStage.PREPARE
        )
    else:
        send_progress_notification(
            user_id, file_id, 0.08, "Processing audio file", stage=TranscriptionStage.PREPARE
        )
    source_url = get_internal_presigned_url(storage_path, expires=3600)

    def _metadata() -> None:
        _extract_metadata_best_effort(file_id, content_type, source_url, task_id)

    if not extract_audio:
        _metadata()
        return

    def _wav() -> None:
        with benchmark_timing.stage(task_id, "ffmpeg"):
            write_wav(source_url, temp_audio_path, audio_stream_index=audio_stream_index)

    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="preproc") as pool:
        wav_future = pool.submit(_wav)
        metadata_future = pool.submit(_metadata)
        wav_future.result()
        # Wait for the metadata so its wall-clock joins the preprocess window rather than
        # racing into the next stage's markers.
        metadata_future.result()


def _extract_metadata_best_effort(
    file_id: int, content_type: str, source_url: str, task_id: str | None = None
) -> None:
    """Probe the original in the engine and store its metadata. Failures never stop the pipeline.

    One ``Media.Probe`` answers everything the file row keeps from the container: the technical
    fields, the container's duration and the audio-track list the UI's track picker offers.
    """
    from app.utils.audio_stream import audio_streams_from_probe

    with benchmark_timing.stage(task_id, "metadata"):
        try:
            probed = probe_source(source_url)
            if probed is None:
                return
            metadata = metadata_from_probe(probed)
            duration = container_duration(probed)
            audio_streams = audio_streams_from_probe(probed.streams)
            with session_scope() as db:
                mf = get_refreshed_object(db, MediaFile, file_id)
                if mf:
                    mf.audio_streams = audio_streams
                    if metadata:
                        update_media_file_metadata(mf, metadata, content_type)
                    if duration:
                        mf.duration = duration
                    if mf.duration:
                        benchmark_timing.set_context(
                            task_id, {"audio_duration_s": float(mf.duration)}
                        )
                    db.commit()
        except (SQLAlchemyError, ValueError):
            logger.warning(
                "Metadata extraction failed for file %s (non-fatal)", file_id, exc_info=True
            )


def _dispatch_waveform_if_missing(
    file_id: int,
    file_uuid: str,
    task_id: str,
    local_wav_path: str = "",
) -> None:
    """Fire waveform generation for files that don't have it yet.

    Fresh uploads skip this if ``MediaFile.waveform_data`` is populated;
    reprocess runs hit that condition. When ``local_wav_path`` is provided
    the waveform task has the engine read the already-decoded 16 kHz WAV in place, avoiding a
    second decode of the original.
    """
    try:
        with session_scope() as db:
            media_file = db.query(MediaFile).filter(MediaFile.id == file_id).first()
            if media_file is None or media_file.waveform_data:
                return
        from app.tasks.waveform import generate_waveform_task

        generate_waveform_task.delay(
            file_id=file_id,
            file_uuid=file_uuid,
            task_id=task_id,
            local_wav_path=local_wav_path or None,
        )
        logger.info(f"Dispatched waveform task for file {file_id} from preprocess")
    except (SQLAlchemyError, KombuError, OSError):
        logger.warning("Waveform dispatch from preprocess failed (non-fatal)", exc_info=True)


def _dispatch_playback_rendition_if_needed(file_id: int, file_uuid: str, storage_path: str) -> None:
    """Queue a browser-playable rendition when no browser can play the original.

    One engine probe of the stored original (``MediaService.Probe``, a header read by range requests). A
    playable original stops here: no task, no encode, no stored copy. The encode itself
    runs as ``media.create_playback_rendition`` on the CPU queue, beside the GPU stage,
    because on a long file it takes longer than preprocessing does. Never raises: a file
    without a rendition still transcribes, and its original stays what plays.
    """
    from app.services.playback_rendition import PlaybackNeed
    from app.services.playback_rendition import classify_playback
    from app.services.playback_rendition import probe_media

    try:
        with session_scope() as db:
            media_file = db.query(MediaFile).filter(MediaFile.id == file_id).first()
            if media_file is None or media_file.playback_path:
                return
            audio_stream_index = media_file.audio_stream_index
        from app.services.minio_service import get_file_url
        from app.services.playback_rendition import PROBE_TIMEOUT_SECONDS

        source = get_file_url(storage_path, expires=PROBE_TIMEOUT_SECONDS)
        need = classify_playback(probe_media(source), audio_stream_index)
        if need is PlaybackNeed.NONE:
            return
        from app.tasks.playback_rendition import create_playback_rendition_task

        create_playback_rendition_task.delay(file_uuid=file_uuid)
        logger.info(f"Queued playback rendition ({need.value}) for file {file_id}")
    except (SQLAlchemyError, KombuError, RuntimeError, ValueError, StorageError, *_STORAGE_ERRORS):
        logger.warning(
            "Playback rendition dispatch failed for file %s (non-fatal)", file_id, exc_info=True
        )


def _mark_pipeline_error(file_uuid: str, task_id: str, raw_error: str) -> dict | None:
    """Fail or requeue the run through the one retry policy (``services/transcription_retry``).

    ``raw_error`` is classified here, once, and is NOT stored (issue #959): the file and
    task rows get the fixed user-facing sentence, ``error_category`` gets the retry code.
    The caller has already logged the raw exception.

    Returns:
        The cancelled chain payload when the run was being cancelled (the policy recorded it
        as cancelled, issue #1163), else None.
    """
    from app.services.error_categorization_service import ErrorCategorizationService
    from app.services.transcription_retry import RunOutcome
    from app.services.transcription_retry import finish_failed_run

    from .context import cancelled_payload

    failure = ErrorCategorizationService.classify_failure(raw_error)
    try:
        with session_scope() as db:
            media_file = db.query(MediaFile).filter(MediaFile.uuid == file_uuid).first()
            file_id = int(media_file.id) if media_file else None
        if file_id is None:
            with session_scope() as db:
                update_task_status(
                    db, task_id, "failed", error_message=failure.user_message, completed=True
                )
            return None
        if finish_failed_run(task_id, file_id, failure) == RunOutcome.CANCELLED:
            return cancelled_payload(file_uuid, file_id, task_id)
    except (SQLAlchemyError, RedisError):
        logger.error("Failed to update error status for run %s", task_id, exc_info=True)
    return None
