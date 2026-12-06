"""Which per-file local models the pipeline can actually honour (issues #1202, #366).

The lightweight models (tiny/base) run on the CPU Whisper worker. Every other local model runs
in ``ot-engine``, which loads models lazily, so any catalog model (either family) whose files are
in the cache is honoured: an unknown id is a 400 ``unknown_local_model`` and a model that is not
downloaded is a 409 ``local_model_not_downloaded``.
"""

from __future__ import annotations

from app.core import local_asr_catalog
from app.core.exceptions import ConflictError
from app.core.exceptions import InvalidInputError
from app.transcription.config import LIGHTWEIGHT_MODELS
from app.transcription.config import TranscriptionConfig


def deployment_model_name() -> str:
    """The deployment's default local model (admin setting, then env, then built-in default)."""
    return TranscriptionConfig._resolve_model_name()


def _require_downloaded_catalog_model(model: str) -> str:
    """The catalog id of ``model`` when its files are in the cache, else a 400 or a 409."""
    from app.services.local_models import cache

    entry = local_asr_catalog.get(local_asr_catalog.canonical_id(model) or "")
    if entry is None:
        raise InvalidInputError(
            {
                "code": "unknown_local_model",
                "message": "This model is not in the list of supported local models.",
            }
        )
    if not cache.is_complete(entry.repo_id, entry.required_files):
        raise ConflictError(
            {
                "code": "local_model_not_downloaded",
                "message": "Download this model before choosing it.",
            }
        )
    return entry.id


def require_servable_whisper_model(model: str | None) -> str | None:
    """Return ``model`` if the pipeline can run it, else raise a 4xx.

    ``None`` (use the deployment's model) and, on the full image, the lightweight models
    always pass. Call it on the value that survives ``effective_whisper_model``: when the
    deployment has locked model choice the client's value is already discarded and there is
    nothing to reject.

    Lite transcribes in the cloud only (#1228): ANY per-file Whisper model is a local
    transcription it cannot run, so it is refused here (409 ``local_asr_unavailable``),
    before an upload is dispatched or a reprocess deletes anything, instead of reaching the
    ``cpu-transcribe`` worker that has no faster-whisper.
    """
    if not model:
        return model
    from app.utils.lite_mode import refuse_on_lite

    refuse_on_lite("local_asr_unavailable")
    if model in LIGHTWEIGHT_MODELS:
        return model
    return _require_downloaded_catalog_model(model)
