"""Local model library: the weight precision of an installed native Whisper model - super_admin.

- ``POST /admin/local-models/precision`` - serve an installed model at one of the precisions the
  engine lists for it (``GET /admin/local-models`` carries them, each with its measured trade)

FP16 is the default and INT8 an opt-in the library discloses the trade of before it is chosen
(``services/local_models/model_precision.py``). The engine runs the change as a job like an install
(an INT8 export first when none is on disk), so its progress is read from the catalog. Same rules
and audit as an install: super_admin, catalog ids only, the catalog profile's floor.
"""

from __future__ import annotations

from fastapi import APIRouter
from fastapi import Depends
from fastapi import Request
from fastapi import Response
from sqlalchemy.orm import Session

from app import models
from app.api.endpoints.auth.dependencies import get_current_active_superuser
from app.api.endpoints.local_models import local_models
from app.api.rate_limit import limiter
from app.api.rate_limit import user_or_ip_key
from app.core import local_asr_catalog as catalog
from app.db.base import get_db
from app.schemas.local_models import LocalModelInstallState
from app.schemas.local_models import LocalModelPrecisionRequest
from app.services.local_models import catalog_profile
from app.services.local_models import engine_install
from app.services.local_models import model_precision
from app.utils.lite_mode import refuse_on_lite

router = APIRouter()


@router.post("/precision", status_code=202, response_model=LocalModelInstallState)
@limiter.limit("10/minute", key_func=user_or_ip_key)
def set_local_model_precision(
    request: Request,
    body: LocalModelPrecisionRequest,
    response: Response,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_active_superuser),
) -> LocalModelInstallState:
    """Ask the engine to serve one installed model at one of the precisions it lists for it."""
    refuse_on_lite("local_asr_unavailable")
    entry = catalog.get(catalog.canonical_id(body.model_id.strip()) or "")
    if entry is None:
        raise local_models._error(400, "unknown_local_model")
    catalog_profile.require_offered(entry, db)
    sets = engine_install.read_sets()
    if sets is None:
        raise local_models._error(503, "engine_unavailable")
    status = sets.get(engine_install.set_name(entry))
    if not engine_install.is_installed(status):
        raise local_models._error(409, "local_model_not_installed")
    offered = [o.precision for o in model_precision.precision_options(entry, status)]
    if len(offered) < 2 or body.precision not in offered:
        raise local_models._error(422, "precision_unsupported")
    try:
        state = model_precision.set_precision(entry, body.precision)
    except engine_install.InstallRefusedError as refused:
        raise local_models._error(refused.status_code, refused.code) from None
    local_models._audit(request, current_user, "precision_set", entry.id, precision=body.precision)
    return state
