"""Instance-wide search synonyms: read and replace the admin's rule list (#1076 SQ-L)."""

import logging
from typing import Any

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.api.deps_context import get_current_context
from app.api.endpoints.auth import get_current_admin_user
from app.db.base import get_db
from app.models.user import User
from app.schemas.search_synonyms import SearchSynonymsResponse
from app.schemas.search_synonyms import SearchSynonymsUpdate
from app.schemas.search_synonyms import current_limits
from app.services.access.request_context import RequestContext
from app.services.opensearch_service import get_opensearch_client
from app.services.search import synonyms
from app.services.search.synonym_analysis import synonyms_supported
from app.services.search.synonym_rules import SynonymRuleError

logger = logging.getLogger(__name__)

router = APIRouter()

#: Needs an operator action (rebuild, unsupported backend) versus a transient fault.
_CONFLICT = {synonyms.KEY_UNSUPPORTED, synonyms.KEY_NEEDS_REBUILD}


def _live_client() -> Any:
    """The live OpenSearch client (building it does no I/O), as a dependency of its own."""
    return get_opensearch_client()


def _response(state: synonyms.SynonymState) -> SearchSynonymsResponse:
    return SearchSynonymsResponse(
        enabled=state.enabled,
        rules=list(state.rules),
        supported=synonyms_supported(),
        limits=current_limits(),
    )


@router.get("/synonyms", response_model=SearchSynonymsResponse)
def get_synonyms(
    ctx: RequestContext = Depends(get_current_context),
    current_user: User = Depends(get_current_admin_user),
    db: Session = Depends(get_db),
) -> Any:
    """The saved synonym switch and rules, with the limits a save is held to."""
    ctx.bypass.require_deployment_scope("Search synonyms")
    return _response(synonyms.load_state(db))


@router.put("/synonyms", response_model=SearchSynonymsResponse)
def put_synonyms(
    body: SearchSynonymsUpdate,
    ctx: RequestContext = Depends(get_current_context),
    current_user: User = Depends(get_current_admin_user),
    db: Session = Depends(get_db),
    client: Any = Depends(_live_client),
) -> Any:
    """Replace the rules and the switch, and reload them into the live index.

    The change takes effect on the next search with no reindex. Nothing is saved unless the
    reload succeeded.

    Raises:
        HTTPException: 422 with ``{code, line}`` for a rule the filter would misread; 409 when
            the deployment cannot apply synonyms or the live index needs the rebuild first;
            503 when the rule file or the reload failed.
    """
    ctx.bypass.require_deployment_scope("Search synonyms")
    try:
        state = synonyms.apply_state(client, enabled=body.enabled, rules=body.rules, db=db)
    except SynonymRuleError as exc:
        raise HTTPException(422, detail={"code": exc.code, "line": exc.line}) from exc
    except synonyms.SynonymsUnavailableError as exc:
        logger.warning("Search synonyms were not applied: %s", exc)
        raise HTTPException(
            409 if exc.code in _CONFLICT else 503, detail={"code": exc.code}
        ) from exc
    logger.info(
        "Search synonyms updated by user %s: enabled=%s rules=%d",
        current_user.id,
        state.enabled,
        len(state.rules),
    )
    return _response(state)
