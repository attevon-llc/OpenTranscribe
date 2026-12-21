"""Which per-file local models the pipeline can actually honour (issues #1202, #366).

Every local model runs in ``ot-engine``, so any offered catalog model (either family) the engine
serves now is honoured: an unknown id is a 400 ``unknown_local_model``, a catalog model no runtime
of the engine serves a 400 ``local_model_not_served``, and a model the engine does not serve now
(its set not installed, or installed since the engine started) a 409
``local_model_not_installed``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.core import local_asr_catalog
from app.core.exceptions import ConflictError
from app.core.exceptions import InvalidInputError
from app.services.local_models.catalog_profile import require_offered
from app.services.transcription.config import TranscriptionConfig

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


def deployment_model_name(db: Session | None = None) -> str:
    """The deployment's default local model (admin setting, then env, then built-in default).

    ``db`` is the caller's session when it has one; otherwise one is opened.
    """
    return TranscriptionConfig._resolve_model_name(db)


def _catalog_entry(model: str) -> local_asr_catalog.LocalAsrModel:
    """The catalog entry ``model`` names (an id or an alias), else a 400 ``unknown_local_model``."""
    entry = local_asr_catalog.get(local_asr_catalog.canonical_id(model) or "")
    if entry is None:
        raise InvalidInputError(
            {
                "code": "unknown_local_model",
                "message": "This model is not in the list of supported local models.",
            }
        )
    return entry


def require_offered_local_model(model: str, db: Session | None = None) -> str:
    """The catalog id of a local ASR configuration's model when this deployment offers it.

    Raises:
        InvalidInputError: 400 ``unknown_local_model`` (not a catalog model) or
            ``local_model_not_served`` (the engine does not serve it).
        AccessDeniedError: 403 ``model_not_offered_in_profile``.
    """
    return require_offered(_catalog_entry(model), db).id


def _require_served_catalog_model(model: str) -> str:
    """The catalog id of ``model`` when the engine serves it now, else a 400 or a 409."""
    from app.services.local_models import engine_install

    entry = _catalog_entry(model)
    if not engine_install.is_served(entry):
        raise ConflictError(
            {
                "code": "local_model_not_installed",
                "message": "Install this model before choosing it.",
            }
        )
    return entry.id


def require_servable_whisper_model(model: str | None, db: Session) -> str | None:
    """Return ``model`` if the pipeline can run it, else raise a 4xx.

    ``None`` (use the deployment's model) always passes. Call it on the value that survives
    ``effective_whisper_model``: when the deployment has locked model choice the client's
    value is already discarded and there is nothing to reject.

    Lite transcribes in the cloud only (#1228): ANY per-file Whisper model is a local
    transcription it cannot run, so it is refused here (409 ``local_asr_unavailable``),
    before an upload is dispatched or a reprocess deletes anything.

    ``db`` is the request's session: the catalog profile the model must be offered under.
    """
    if not model:
        return model
    from app.utils.lite_mode import refuse_on_lite

    refuse_on_lite("local_asr_unavailable")
    named = local_asr_catalog.find(model)
    if named is not None:
        require_offered(named, db)
    return _require_served_catalog_model(model)
