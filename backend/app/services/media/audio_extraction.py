"""Audio-track extraction and its derived-cache keys (mixin of ``VideoProcessingService``).

Split out of ``video_processing_service``. The engine writes the audio file (``MediaService.Render``,
an audio export) reading the original through a presigned URL, so nothing is downloaded here.
``extract_audio`` opens no session of its own beyond ``_media_filename``'s short one, which closes
before the engine call.
"""

import logging
import tempfile
from pathlib import Path

from app.engine_client import media as engine_media
from app.engine_client.errors import EngineMediaError
from app.services.media.video_processing_host import VideoProcessingHost
from app.services.storage.minio_service import STORAGE_UNAVAILABLE_ERRORS
from app.services.storage.minio_service import get_internal_presigned_url
from app.services.transcription.error_categorization_service import NO_AUDIO_TRACKS_MESSAGE

logger = logging.getLogger(__name__)


class NoAudioTrackError(Exception):
    """Raised when a media file has no audio stream to extract."""


#: How long the engine may take to write one audio file.
EXPORT_TIMEOUT_SECONDS = 3600.0

#: ``audio_format`` of a cached ``mp3`` / ``wav`` file: its extension and MIME type. ``original``
#: has no entry because the engine picks both from the source codec.
_AUDIO_PRESETS: dict[str, tuple[str, str]] = {
    "mp3": ("mp3", "audio/mpeg"),
    "wav": ("wav", "audio/wav"),
}

#: The MIME type an ``original`` download was stored under to its extension (the cache key
#: carries none).
_CONTENT_TYPE_TO_EXT: dict[str, str] = {
    "audio/mp4": "m4a",
    "audio/mpeg": "mp3",
    "audio/opus": "opus",
    "audio/ogg": "ogg",
    "audio/flac": "flac",
    "audio/ac3": "ac3",
    "audio/eac3": "eac3",
    "audio/wav": "wav",
}


class AudioExtractionMixin(VideoProcessingHost):
    """Extract and cache a media file's audio track (mixed into ``VideoProcessingService``)."""

    @staticmethod
    def _audio_base(original_filename: str) -> str:
        return (
            original_filename.rsplit(".", 1)[0] if "." in original_filename else original_filename
        )

    def audio_cache_key(self, file_id: int, original_filename: str, audio_format: str) -> str:
        """Deterministic cache key for an extracted audio file.

        ``mp3``/``wav`` carry their extension; ``original`` uses an extension-less key
        because the real extension depends on the (later-probed) source codec — it is
        recovered from the cached object's stored content type.

        ``file_id`` leads, exactly as in :meth:`generate_cache_key` (cache key hardening), so
        a key belongs to exactly one file and ``derived/{file_id}_`` is the complete set of a
        file's current derived objects, which a takedown relies on to remove them
        (``media_revocation_cache``). Keys written before that carried no id; they are never
        read, are removed with their file (:meth:`derived_cache_keys`) and are swept once by
        ``cache_management_service.reclaim_legacy_audio_cache``.
        """
        base = self._audio_base(original_filename)
        if audio_format == "original":
            return f"{self.DERIVED_CACHE_PREFIX}{file_id}_{base}_audio_original"
        ext = "mp3" if audio_format == "mp3" else "wav"
        return f"{self.DERIVED_CACHE_PREFIX}{file_id}_{base}_audio_{audio_format}.{ext}"

    def peek_cached_audio(
        self, file_id: int, original_filename: str, audio_format: str
    ) -> tuple[str, str, str] | None:
        """Return ``(cache_key, ext, content_type)`` if already cached, else None.

        Pure metadata lookup — never runs ffmpeg — so the API can hand back a
        presigned URL instantly on a cache hit.
        """
        normalized = audio_format.lower()
        if normalized not in ("mp3", "wav", "original"):
            normalized = "mp3"
        cache_key = self.audio_cache_key(file_id, original_filename, normalized)
        if not self.is_video_cached(cache_key):
            return None
        if normalized in _AUDIO_PRESETS:
            ext, content_type = _AUDIO_PRESETS[normalized]
            return cache_key, ext, content_type
        # original: recover ext/content_type from the stored object metadata.
        try:
            stat = self.minio_service.stat_object(self.cache_bucket, cache_key)
            content_type = getattr(stat, "content_type", None) or "audio/mpeg"
        except STORAGE_UNAVAILABLE_ERRORS:
            logger.warning(
                "Could not read stored audio metadata for %s; assuming audio/mpeg",
                cache_key,
                exc_info=True,
            )
            content_type = "audio/mpeg"
        return cache_key, _CONTENT_TYPE_TO_EXT.get(content_type, "m4a"), content_type

    def presigned_download_url(
        self, cache_key: str, download_filename: str, content_type: str
    ) -> str:
        """Browser-reachable presigned GET URL for a cached object (forces download)."""
        from app.services.storage.minio_service import get_presigned_download_url

        return get_presigned_download_url(
            cache_key,
            bucket_name=self.cache_bucket,
            download_filename=download_filename,
            content_type=content_type,
        )

    def extract_audio(
        self,
        file_id: int,
        original_object_name: str,
        audio_format: str = "mp3",
    ) -> tuple[str, str, str]:
        """Extract the audio track of a media file and cache it.

        Takes no ``Session``: the filename lookup gets its own short session,
        which closes before the MinIO download and the ffmpeg transcode below.

        Args:
            file_id: Media file ID.
            original_object_name: MinIO object name for the original media.
            audio_format: One of ``mp3``, ``wav`` or ``original`` (lossless stream copy).

        Returns:
            Tuple of ``(cache_key, extension, content_type)``.

        Raises:
            NoAudioTrackError: If the source has no audio stream.
            EngineError: The engine could not write the file.
        """
        original_filename = self._media_filename(file_id)

        normalized = audio_format.lower()
        if normalized not in ("mp3", "wav", "original"):
            normalized = "mp3"

        # Fast path: already cached (no download, no ffmpeg).
        cached = self.peek_cached_audio(file_id, original_filename, normalized)
        if cached:
            logger.info(f"Using cached audio for file {file_id} ({cached[0]})")
            return cached

        cache_key = self.audio_cache_key(file_id, original_filename, normalized)
        source = engine_media.presigned_source(
            get_internal_presigned_url(original_object_name, expires=3600)
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            output_path = Path(temp_dir) / "audio"
            try:
                with open(output_path, "wb") as out:
                    exported = engine_media.render_audio_export(
                        source,
                        out,
                        audio_format=normalized,
                        audio_stream_index=self._media_audio_stream_index(file_id),
                        timeout_s=EXPORT_TIMEOUT_SECONDS,
                    )
            except EngineMediaError as e:
                if e.user_message == NO_AUDIO_TRACKS_MESSAGE:
                    raise NoAudioTrackError("This file has no audio track to download.") from e
                raise

            self._upload_to_cache(
                output_path, cache_key, exported.extension, content_type=exported.content_type
            )
            return cache_key, exported.extension, exported.content_type
