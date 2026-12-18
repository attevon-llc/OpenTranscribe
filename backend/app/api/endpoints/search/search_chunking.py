"""Admin transcript chunk size (``/search/chunking``): DB-backed, no restart (#566).

A change applies to files indexed afterwards. The settings page compares it with what the live
index was built with (``GET /search/reindex/status``) and offers the reindex.
"""

from __future__ import annotations

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Request
from sqlalchemy.orm import Session

import app.core.constants.search as search_constants
from app import models
from app.api.deps_context import get_current_context
from app.api.endpoints.auth import get_current_admin_user
from app.auth.audit import audit_logger
from app.auth.audit_events import AuditEventType
from app.auth.audit_events import AuditOutcome
from app.db.base import get_db
from app.schemas.search import SearchChunkingSettings
from app.schemas.search import SearchChunkingUpdate
from app.services.access.request_context import RequestContext
from app.services.search.chunking_settings import resolve_chunk_params
from app.services.search.chunking_settings import validate_chunk_params
from app.services.system.system_settings_service import set_setting
from app.utils.client_ip import known_client_ip

router = APIRouter()


def _current(db: Session) -> SearchChunkingSettings:
    params = resolve_chunk_params(db)
    return SearchChunkingSettings(
        target_words=params.target_words,
        overlap_words=params.overlap_words,
        default_target_words=search_constants.DEFAULT_SEARCH_CHUNK_TARGET_WORDS,
        default_overlap_words=search_constants.DEFAULT_SEARCH_CHUNK_OVERLAP_WORDS,
        target_words_min=search_constants.SEARCH_CHUNK_TARGET_WORDS_RANGE[0],
        target_words_max=search_constants.SEARCH_CHUNK_TARGET_WORDS_RANGE[1],
        overlap_words_min=search_constants.SEARCH_CHUNK_OVERLAP_WORDS_RANGE[0],
        overlap_words_max=search_constants.SEARCH_CHUNK_OVERLAP_WORDS_RANGE[1],
    )


@router.get("/chunking", response_model=SearchChunkingSettings)
def get_chunking(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_admin_user),
) -> SearchChunkingSettings:
    """The chunk size and overlap in force, with their defaults and limits."""
    return _current(db)


@router.put("/chunking", response_model=SearchChunkingSettings)
def update_chunking(
    request: Request,
    body: SearchChunkingUpdate,
    ctx: RequestContext = Depends(get_current_context),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_admin_user),
) -> SearchChunkingSettings:
    """Store the chunk size and overlap. Files already indexed keep their chunks until reindexed.

    The setting is deployment-wide, so a multi-tenant deployment lets only a super admin write it.
    """
    ctx.bypass.require_deployment_scope("Search chunking")
    problem = validate_chunk_params(body.target_words, body.overlap_words)
    if problem:
        raise HTTPException(status_code=422, detail=problem)
    set_setting(
        db,
        search_constants.SEARCH_CHUNK_TARGET_WORDS_KEY,
        body.target_words,
        "Transcript chunk size for search and RAG, in words",
    )
    set_setting(
        db,
        search_constants.SEARCH_CHUNK_OVERLAP_WORDS_KEY,
        body.overlap_words,
        "Words shared between the pieces of a long speaker turn",
    )
    audit_logger.log(
        event_type=AuditEventType.ADMIN_SETTINGS_CHANGE,
        outcome=AuditOutcome.SUCCESS,
        user_id=current_user.id,
        username=str(current_user.email),
        source_ip=known_client_ip(request),
        details={"area": "search", "fields": ["chunk_overlap_words", "chunk_target_words"]},
    )
    return _current(db)
