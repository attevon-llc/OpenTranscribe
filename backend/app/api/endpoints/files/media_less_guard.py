"""Route guards for a file with no media: an imported transcript (``source_kind = 'import'``).

Two answers, chosen by what the caller asked for:

* **A thing to fetch** (media, waveform, a download, a playback session) is a 404: there is no
  such resource. :func:`require_media`.
* **An action that needs the recording** (re-transcribe, re-diarize, speaker clustering,
  speaker attributes) is a 409 with the reason, so the UI can say why. :func:`media_less_refusal`.

The storage seam (``minio_service.refuse_no_media_key``) is the backstop for a route that never
calls these. The frontend gates on ``hasPlayableMedia`` and never shows these controls, so a
caller here is a script or a stale tab.
"""

from __future__ import annotations

from collections.abc import Sequence

from fastapi import HTTPException
from fastapi import status

from app.core.media_origin import has_media
from app.core.pipeline_stages import MEDIA_LESS_REFUSED_STAGES
from app.models.media import MediaFile

NO_MEDIA_DETAIL = "This file is an imported transcript, so it has no media."


def require_media(media_file: MediaFile) -> None:
    """404 when ``media_file`` has no media to serve.

    Raises:
        HTTPException: 404 for an imported transcript.
    """
    if not has_media(media_file.source_kind):
        raise HTTPException(status.HTTP_404_NOT_FOUND, NO_MEDIA_DETAIL)


def media_less_refusal(media_file: MediaFile, stages: Sequence[str] | None) -> str | None:
    """The sentence that refuses a reprocess of a media-less file, or ``None`` when it can run.

    A full reprocess (no stages) re-transcribes, so it is refused. Selected stages are refused
    when any of them needs the recording or its voiceprints; the transcript-derived ones
    (search index, analytics, summary, topics) run as for any file.
    """
    if has_media(media_file.source_kind):
        return None
    if stages and not MEDIA_LESS_REFUSED_STAGES.intersection(stages):
        return None
    return (
        "This file is an imported transcript. It has no recording to re-transcribe or "
        "re-analyse, so only the search index, analytics, summary and topics can be re-run."
    )
