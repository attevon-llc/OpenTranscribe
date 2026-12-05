"""ffmpeg output arguments for test media the SHIPPED ffmpeg can actually encode.

The backend images build ffmpeg with ``backend/docker/ffmpeg.sh``, which links only the
external libraries the application itself uses. The product DECODES Vorbis, Opus and VP9
with FFmpeg's native decoders, but never encodes them, so libvorbis, libopus and libvpx are
deliberately absent. A fixture written with ``-c:a libvorbis`` therefore worked on a host
ffmpeg and failed in the image the gate runs (exit 8, "Unknown encoder").

FFmpeg's native ``vorbis`` and ``opus`` encoders produce the same bitstreams; both are
flagged experimental, and the Vorbis one only takes stereo. No native VP8/VP9/AV1 encoder
exists, so the one WebM case remuxes a committed fixture (``media/vp9_opus.webm``, how it was
made is in ``media/README.md``) instead of encoding one.
"""

from __future__ import annotations

from pathlib import Path

MEDIA_DIR = Path(__file__).resolve().parent / "media"

#: Ogg Vorbis from FFmpeg's native encoder.
VORBIS = ("-ac", "2", "-c:a", "vorbis", "-strict", "experimental")
#: Ogg Opus from FFmpeg's native encoder, which accepts only 48 kHz.
OPUS = ("-c:a", "opus", "-strict", "experimental", "-ar", "48000")
#: VP9 + Opus WebM, stream-copied from the committed fixture (no encoder involved).
WEBM_VP9_OPUS = ("-i", str(MEDIA_DIR / "vp9_opus.webm"), "-c", "copy")
