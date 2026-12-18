"""Which local ASR models this deployment may offer: the catalog profile (D4).

Two profiles (``core/local_asr_catalog.offered_models``): ``self_hosted`` offers every model the
engine serves, restricted ones included; ``hosted`` only the commercially usable ones with word
times. A catalog row the engine does not serve is offered by neither.

The profile is derived, never a second "edition" setting: the cloud edition
(``DEPLOYMENT_EDITION=cloud``) is always ``hosted``, and a community deployment reads the
``SystemSettings`` key ``asr.model_catalog_profile`` (default ``self_hosted``), so an
administrator may tighten a community install to ``hosted`` but cannot loosen a cloud build. A
stored value that is not a profile name fails closed to ``hosted``.

Every surface that lists, downloads, selects or runs a model goes through :func:`offered_models`
or :func:`require_offered`: the model library, the provider catalog, ``/local-model/set``, the
per-file choice and the engine request.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from app.core import local_asr_catalog as catalog
from app.core.capabilities import edition
from app.core.constants.asr import ASR_MODEL_CATALOG_PROFILE_KEY
from app.core.exceptions import AccessDeniedError
from app.core.exceptions import InvalidInputError
from app.services.system import system_settings_service

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

NOT_OFFERED_CODE = "model_not_offered_in_profile"
NOT_OFFERED_MESSAGE = "This model is not offered by this deployment's licence profile."
NOT_SERVED_CODE = "local_model_not_served"
NOT_SERVED_MESSAGE = (
    "This model is not served by this server's transcription engine. Choose another model."
)
HOSTED = "hosted"
_CLOUD_EDITION = "cloud"


def _stored_profile(db: Session) -> str:
    raw = system_settings_service.get_setting(db, ASR_MODEL_CATALOG_PROFILE_KEY, None)
    if raw is None or not raw.strip():
        return "self_hosted"
    value = raw.strip()
    if value in catalog.PROFILES:
        return value
    logger.warning(
        "Ignoring an unknown %s value; using the hosted profile", ASR_MODEL_CATALOG_PROFILE_KEY
    )
    return HOSTED


def catalog_profile(db: Session | None = None) -> str:
    """The deployment's catalog profile; opens its own session when ``db`` is ``None``."""
    if edition() == _CLOUD_EDITION:
        return HOSTED
    if db is not None:
        return _stored_profile(db)
    from app.db.session_utils import session_scope

    with session_scope() as own:
        return _stored_profile(own)


def offered_models(db: Session | None = None) -> tuple[catalog.LocalAsrModel, ...]:
    """The catalog entries this deployment's profile offers."""
    return catalog.offered_models(catalog_profile(db))


def require_offered(
    entry: catalog.LocalAsrModel, db: Session | None = None
) -> catalog.LocalAsrModel:
    """Return ``entry`` when this deployment offers it, else raise.

    Raises:
        InvalidInputError: 400 ``local_model_not_served``, the engine does not serve the model, so
            no profile offers it.
        AccessDeniedError: 403 ``model_not_offered_in_profile``, the profile hides it.
    """
    if entry.id not in {m.id for m in offered_models(db)}:
        if not entry.engine_served:
            raise InvalidInputError({"code": NOT_SERVED_CODE, "message": NOT_SERVED_MESSAGE})
        raise AccessDeniedError({"code": NOT_OFFERED_CODE, "message": NOT_OFFERED_MESSAGE})
    return entry
