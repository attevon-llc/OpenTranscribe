"""Subtitle embedding (mixin of ``VideoProcessingService``).

Split out of ``video_processing_service``. The engine muxes the SRT into a copy of the video
(``MediaService.Render``, a subtitle mux), reading the original through a presigned URL, so
nothing is downloaded here. Same session-lifetime contract as there: the two reads (the reader's
export policy, the transcript for the SRT) each open their **own** short session, so no
transaction spans the engine call.
"""

import logging
import os
import tempfile
from pathlib import Path

from app.core.redaction_config import EffectiveRedactionConfig
from app.db.session_utils import session_scope
from app.engine_client import media as engine_media
from app.services.minio_service import get_internal_presigned_url
from app.services.redaction.config import resolve_effective_config
from app.services.redaction.export_policy import ExportRedactionNotReadyError
from app.services.redaction.export_policy import export_masking_is_pending
from app.services.redaction.export_policy import export_policy_fingerprint
from app.services.subtitle_service import SubtitleService
from app.services.video_processing_host import VideoProcessingHost

logger = logging.getLogger(__name__)

#: How long the engine may take to mux the subtitles into one video.
SUBTITLE_MUX_TIMEOUT_SECONDS = 1800.0

#: The containers a subtitle embed can write; anything else is MP4.
_CONTAINERS = frozenset({"mp4", "mkv"})


class VideoSubtitleBurnMixin(VideoProcessingHost):
    """Burn a transcript into a video (mixed into ``VideoProcessingService``)."""

    def _notify_progress(
        self,
        user_id: int | None,
        file_id: int,
        status: str,
        progress: int | None = None,
        error: str | None = None,
    ) -> None:
        """Send progress notification if user_id is provided."""
        if user_id:
            self._send_download_progress_sync(user_id, file_id, status, progress, error)

    @staticmethod
    def _resolve_export_policy(file_id: int, redaction_user_id: int) -> EffectiveRedactionConfig:
        """The reader's effective policy for this render, in a short session of its own.

        Resolved at RUN time, not captured at dispatch: an admin who tightens the
        redaction floor while an ffmpeg job is queued should be obeyed by the video
        that comes out. See ``services/redaction/export_policy.py`` for why the
        requesting user rather than the file owner.

        The tenant floor (issue #982/#987) consulted here is the FILE's own
        ``organization_id`` — this Celery task carries no request context to read
        the requester's own active org from (#988), and the file's tenant is what
        the floor governs regardless of which member is reading it.

        Raises:
            ExportRedactionNotReadyError: The policy masks this file but its detection
                scan has produced no spans yet.
        """
        from app.models.media import MediaFile

        with session_scope() as db:
            row = (
                db.query(MediaFile.redaction_status, MediaFile.organization_id)
                .filter(MediaFile.id == file_id)
                .first()
            )
            status = row.redaction_status if row else None
            organization_id = row.organization_id if row else None
            cfg = resolve_effective_config(db, redaction_user_id, organization_id=organization_id)
        if export_masking_is_pending(cfg, status):
            raise ExportRedactionNotReadyError(
                "Content redaction has not finished for this file, so its subtitles "
                "could not be masked. Try again once detection completes."
            )
        return cfg

    def _generate_subtitles(
        self,
        file_id: int,
        include_speakers: bool,
        redaction_cfg: EffectiveRedactionConfig,
    ) -> bytes:
        """The transcript as SRT text, masked by ``redaction_cfg``.

        The transcript read gets its **own** short session, which closes before the engine call.

        ``redaction_cfg`` is required (issue #85). This SRT is about to be embedded in a
        downloadable video, so it is the least recoverable export surface in the product; it
        used to be rendered with no policy at all. Nothing is ever revealed here: the embed has
        no ``?redact=false`` counterpart.
        """
        with session_scope() as db:
            content = SubtitleService.generate_srt_content(
                db, file_id, include_speakers, redaction_cfg
            )
        return content.encode("utf-8")

    def _process_video_in_temp_dir(
        self,
        file_id: int,
        original_object_name: str,
        user_id: int | None,
        include_speakers: bool,
        output_format: str,
        cache_key: str,
        redaction_cfg: EffectiveRedactionConfig,
    ) -> str:
        """Mux the subtitles into the video in the engine and cache the result."""
        container = output_format.lower() if output_format.lower() in _CONTAINERS else "mp4"
        self._notify_progress(user_id, file_id, "processing", 20)
        subtitles = self._generate_subtitles(file_id, include_speakers, redaction_cfg)
        self._notify_progress(user_id, file_id, "processing", 30)
        source = engine_media.presigned_source(
            get_internal_presigned_url(original_object_name, expires=3600)
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            output_path = Path(temp_dir) / f"output.{container}"
            self._notify_progress(user_id, file_id, "processing", 50)
            with open(output_path, "wb") as out:
                engine_media.render_subtitle_mux(
                    source,
                    subtitles,
                    out,
                    container=container,
                    timeout_s=SUBTITLE_MUX_TIMEOUT_SECONDS,
                )
            logger.info(f"Output file size: {os.path.getsize(output_path)} bytes")

            # Upload to cache
            self._notify_progress(user_id, file_id, "processing", 80)
            self._upload_to_cache(output_path, cache_key, container)
            self._notify_progress(user_id, file_id, "completed", 100)

            return cache_key

    def embed_subtitles_in_video(
        self,
        file_id: int,
        original_object_name: str,
        user_id: int | None = None,
        include_speakers: bool = True,
        output_format: str = "mp4",
        original_filename: str | None = None,
        *,
        redaction_cfg: EffectiveRedactionConfig,
    ) -> str:
        """
        Embed subtitles into a video file through the engine.

        Takes no ``Session``: the engine call below is minutes long and must not share a
        transaction with anything. The two reads it needs open their own short sessions (see
        :meth:`_media_filename` / :meth:`_generate_subtitles`).

        Args:
            file_id: Media file ID
            original_object_name: Object name of the original video in the media bucket
            user_id: Recipient of progress notifications, if any
            include_speakers: Whether to include speaker labels
            output_format: Output video format (mp4 or mkv)
            original_filename: Pre-read filename, so a caller that already has it
                does not pay for a second lookup.
            redaction_cfg: The reader's effective policy. Keyword-only and required —
                the embedded subtitles are masked with it, and its fingerprint keys
                the cache so one reader's render is never served to another whose
                policy differs (issue #85).

        Returns:
            The cache key of the processed video file with embedded subtitles
        """
        filename = original_filename or self._media_filename(file_id)
        cache_key = self.generate_cache_key(
            file_id,
            filename,
            include_speakers,
            redaction_fingerprint=export_policy_fingerprint(redaction_cfg),
        )

        # Return cached version if available
        if self.is_video_cached(cache_key):
            logger.info(f"Using cached video for file {file_id}")
            self._notify_progress(user_id, file_id, "completed")
            return cache_key

        self._notify_progress(user_id, file_id, "processing", 10)

        try:
            return self._process_video_in_temp_dir(
                file_id,
                original_object_name,
                user_id,
                include_speakers,
                output_format,
                cache_key,
                redaction_cfg,
            )
        except Exception as e:
            logger.error(f"Video processing error for file {file_id}: {e}")
            self._notify_progress(user_id, file_id, "error", error=str(e))
            raise

    def process_video_with_subtitles(
        self,
        file_id: int,
        original_object_name: str,
        user_id: int | None = None,
        include_speakers: bool = True,
        output_format: str = "mp4",
        *,
        redaction_user_id: int,
    ) -> str:
        """
        Complete workflow to process a video with embedded subtitles.

        Takes no ``Session``. The filename lookup below happens in its own short
        session which closes **before** the engine call.

        Args:
            file_id: Media file ID
            original_object_name: MinIO object name for the original video
            user_id: Recipient of progress notifications, if any
            include_speakers: Whether to include speaker labels
            output_format: Output video format
            redaction_user_id: Whose redaction policy masks the embedded subtitles.
                Keyword-only and required: this render used to apply no policy at all,
                which is unrecoverable once the text is in the file (issue #85). Distinct
                from ``user_id``, which only addresses progress notifications and is
                deliberately ``None`` on the SSE path.

        Returns:
            The cache key of the processed video

        Raises:
            ExportRedactionNotReadyError: The reader's policy masks this file and its
                detection scan has not produced spans yet.
        """
        # Resolved BEFORE the cache probe: the fingerprint is part of the key, and a
        # file whose scan is still running must be refused rather than served.
        redaction_cfg = self._resolve_export_policy(file_id, redaction_user_id)
        filename = self._media_filename(file_id)
        return self.embed_subtitles_in_video(
            file_id=file_id,
            original_object_name=original_object_name,
            user_id=user_id,
            include_speakers=include_speakers,
            output_format=output_format,
            original_filename=filename,
            redaction_cfg=redaction_cfg,
        )
