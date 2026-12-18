"""The one service-layer door to ``tasks.transcription.dispatch_transcription_pipeline``.

The dispatcher builds a Celery chain from the stage task modules, so it lives in
``app.tasks``; a service that has to start a run (upload tail, stuck-file recovery, retry)
reaches it here. The import is late on purpose: ``tasks`` imports ``services``, and the
import-linter ignore for this one edge is the single recorded exception, not one per caller.
"""

from typing import Any


def dispatch_transcription_pipeline(file_uuid: str, **options: Any) -> str:
    """Start the 3-stage transcription chain; ``options`` are the task package function's."""
    from app.tasks.transcription import dispatch_transcription_pipeline as _dispatch

    return _dispatch(file_uuid, **options)
