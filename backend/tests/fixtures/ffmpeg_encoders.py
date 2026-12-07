"""ffmpeg output arguments for test media the SHIPPED ffmpeg can actually encode.

The backend images build ffmpeg with ``backend/docker/ffmpeg.sh``, which links only the
external libraries the application itself uses and enables no encoder it does not need. The
product DECODES Vorbis, Opus and VP9, but never encodes them: libvorbis, libopus and libvpx are
absent, and so are FFmpeg's native ``vorbis`` and ``opus`` encoders (``Unknown encoder``, exit
8). A fixture written with ``-c:a libvorbis`` worked on a host ffmpeg and failed in the image
the gate runs.

So the Ogg Vorbis, Ogg Opus and WebM (VP9 + Opus) cases remux a committed fixture with
``-c copy`` (``media/tone.ogg``, ``media/tone.opus``, ``media/vp9_opus.webm``; how each was made
is in ``media/README.md``) instead of encoding one.
"""

from __future__ import annotations

from pathlib import Path

MEDIA_DIR = Path(__file__).resolve().parent / "media"

#: Ogg Vorbis, stream-copied from the committed fixture (no encoder involved).
VORBIS = ("-i", str(MEDIA_DIR / "tone.ogg"), "-c", "copy")
#: Ogg Opus, stream-copied from the committed fixture.
OPUS = ("-i", str(MEDIA_DIR / "tone.opus"), "-c", "copy")
#: VP9 + Opus WebM, stream-copied from the committed fixture.
WEBM_VP9_OPUS = ("-i", str(MEDIA_DIR / "vp9_opus.webm"), "-c", "copy")
