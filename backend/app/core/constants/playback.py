"""Coded defaults and limits of on-demand playback (remux and HLS)."""

# On-demand browser playback (the media playback design notes). DB-backed
# SystemSettings ``playback.video_transcode`` and ``playback.max_height``, edited in the admin
# UI with no restart. Resource bounds (cache size, sessions, threads) are deployment facts and live
# in the engine's TOML, not here.
#   auto - a video the browser cannot decode is transcoded to H.264 / AAC on demand
#   off  - such a video plays its sound only
PLAYBACK_VIDEO_TRANSCODE_MODES = ("auto", "off")
DEFAULT_PLAYBACK_VIDEO_TRANSCODE = "auto"
#: The tallest transcoded picture, in pixels (a taller source is scaled down, never up).
PLAYBACK_MAX_HEIGHTS = (480, 720, 1080)
DEFAULT_PLAYBACK_MAX_HEIGHT = 720
#: ``playback.video_encoder``: ``auto`` uses the card's hardware encoder (NVENC) while one is free,
#: and libx264 otherwise; ``cpu`` never touches the GPU. A copied picture (``hls_copy``) needs
#: neither.
PLAYBACK_VIDEO_ENCODERS = ("auto", "cpu")
DEFAULT_PLAYBACK_VIDEO_ENCODER = "auto"
#: ``playback.storage_mode``: ``on_demand`` renders segments when a viewer asks and keeps them in the
#: engine's bounded cache; ``pre_render`` also renders every file that needs it once, in the
#: background, and stores the HLS objects beside the original (``<storage_path>.hls/``).
PLAYBACK_STORAGE_MODES = ("on_demand", "pre_render")
DEFAULT_PLAYBACK_STORAGE_MODE = "on_demand"
#: Object-key prefix of a stored pre-render and the playlist ``media_file.playback_path`` names.
PLAYBACK_PRE_RENDER_SUFFIX = ".hls"
PLAYBACK_PRE_RENDER_PLAYLIST = "main.m3u8"
#: A pre-render waits on the engine in Celery retries, not in a sleeping worker: one poll every
#: ``..._POLL_SECONDS``, at most ``..._MAX_POLLS`` times (4 hours) before the file is given up on.
PLAYBACK_PRE_RENDER_POLL_SECONDS = 15
PLAYBACK_PRE_RENDER_MAX_POLLS = 960
#: Files the admin backfill visits per batch.
PLAYBACK_PRE_RENDER_BACKFILL_BATCH = 100
#: Segment length the engine cuts (``[playback] segment_seconds``, default 6). The backend only uses
#: it to bound a ``seg/<n>`` request before forwarding; the engine's own count is exact.
PLAYBACK_SEGMENT_SECONDS = 6
#: Segment bound for a file whose duration is unknown (about 33 hours of 6 s segments).
PLAYBACK_UNKNOWN_DURATION_SEGMENTS = 20_000
#: The proxy's read timeout: above the engine's own segment wait, so the engine answers (503)
#: before the proxy gives up.
PLAYBACK_PROXY_READ_TIMEOUT_S = 35.0
PLAYBACK_PROXY_MAX_CONNECTIONS = 16
#: One-time playback migration (``tasks/playback_migration``): ``SystemSettings`` keys whose value
#: ``"true"`` records that a pass reached the end of the library. An administrator deletes the row
#: to run a pass again.
PLAYBACK_LEGACY_RETIRE_DONE_KEY = "playback_legacy_retire_done"
PLAYBACK_PROFILE_BACKFILL_DONE_KEY = "playback_profile_backfill_done"
PLAYBACK_MIGRATION_BATCH = 100
