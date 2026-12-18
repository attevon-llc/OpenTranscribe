"""Coded defaults and limits of media processing: thumbnails."""

# Thumbnail settings (WebP optimized, preserves aspect ratio)
THUMBNAIL_MAX_DIMENSION = 1280  # Longest edge - Full HD for crisp display on any screen
THUMBNAIL_QUALITY_WEBP = 75  # WebP quality (replaces JPEG 85)
# Frame choice: seek a fraction into the media, then let ffmpeg's ``thumbnail`` filter pick the
# most representative non-black frame out of a bounded, evenly sampled batch.
THUMBNAIL_DEFAULT_SEEK_SECONDS = 1.0  # Unknown duration and very short clips
THUMBNAIL_SEEK_FRACTION = 0.05  # Share of the duration to skip (opening slates, title cards)
THUMBNAIL_MAX_SEEK_SECONDS = 30.0  # Never seek deeper than this, however long the media
THUMBNAIL_SAMPLE_FPS = 2  # Candidate frames per second of media
THUMBNAIL_CANDIDATE_FRAMES = 20  # Batch size handed to the ``thumbnail`` filter (10 s window)
THUMBNAIL_BLACK_PERCENT = 98  # A frame at least this % black is not a candidate (blackframe)
# The engine draws the thumbnail (MediaService.Thumbnail); a slow source read fails it, not the upload.
THUMBNAIL_ENGINE_TIMEOUT_S = 120.0

# One-time thumbnail passes (scale plan 5.2). ``SystemSettings`` keys whose value ``"true"``
# records that a pass reached the end of the library; startup then dispatches nothing. Absent
# (the coded default) means not done. An administrator deletes the row to run a pass again
# (docs-site/docs/operations/runbooks.md).
THUMBNAIL_BACKFILL_DONE_KEY = "thumbnail_backfill_done"
THUMBNAIL_WEBP_MIGRATION_DONE_KEY = "thumbnail_webp_migration_done"
