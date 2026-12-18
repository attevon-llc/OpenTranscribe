"""
API endpoints for AI summarization prompt management

Sibling modules: tenant/sharing gates (``prompts_access``), the active prompt
(``prompts_active``) and the shared library (``prompts_sharing``).
"""

import contextlib
import logging
from datetime import UTC
from datetime import datetime
from typing import Any
from typing import cast

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Query
from fastapi import Request
from sqlalchemy import ColumnElement
from sqlalchemy import and_
from sqlalchemy import not_
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app import models
from app import schemas
from app.api.deps_context import get_current_context
from app.api.endpoints.auth import get_current_active_user
from app.api.endpoints.summaries import prompts_active
from app.api.endpoints.summaries import prompts_sharing
from app.api.endpoints.summaries.prompts_access import _assert_under_prompt_limit
from app.api.endpoints.summaries.prompts_access import _is_usable
from app.api.endpoints.summaries.prompts_access import _shared_in_tenant
from app.api.endpoints.summaries.prompts_access import _usable_by
from app.auth.audit import audit_logger
from app.auth.audit import request_org_id
from app.auth.audit_events import AuditEventType
from app.auth.audit_events import AuditOutcome
from app.core.prompt_content_types import SELECTABLE_CONTENT_TYPES
from app.db.base import get_db
from app.middleware.audit import get_request_context
from app.services.access.request_context import RequestContext
from app.services.access.uuid_helpers import get_prompt_by_uuid
from app.services.summaries.summary_prompt_queries import clear_active_prompt_settings
from app.services.summaries.summary_prompt_queries import get_active_prompt_setting
from app.services.summaries.summary_prompt_queries import linked_collection_rows
from app.services.summaries.summary_prompt_queries import list_prompts_page
from app.services.summaries.summary_prompt_queries import prompt_by_id_matching
from app.services.summaries.summary_prompt_queries import prompts_for_content_type
from app.services.summaries.summary_prompt_queries import users_by_id

router = APIRouter()
logger = logging.getLogger(__name__)


def _linked_collections_by_prompt(
    db: Session, prompt_ids: list[int], user_id: int
) -> dict[int, list[schemas.LinkedCollection]]:
    """Collections of the current user that use each prompt as their default."""
    collection_map: dict[int, list[schemas.LinkedCollection]] = {}
    if not prompt_ids:
        return collection_map
    for row in linked_collection_rows(db, prompt_ids, user_id):
        pid = row[0]
        if pid is None:
            continue
        if pid not in collection_map:
            collection_map[pid] = []
        collection_map[pid].append(schemas.LinkedCollection(uuid=row[1], name=row[2]))
    return collection_map


def _with_collections_and_authors(
    db: Session,
    prompts: list[Any],
    collection_map: dict[int, list[schemas.LinkedCollection]],
    user_id: int,
) -> list[schemas.SummaryPromptWithCollections]:
    """Attach linked collections, ownership and creator/sharer attribution to each prompt."""
    # Batch-fetch users referenced for attribution: creators + sharers
    referenced_ids = {p.user_id for p in prompts if p.user_id and p.user_id != user_id}
    referenced_ids |= {p.shared_by for p in prompts if p.shared_by}
    users = users_by_id(db, referenced_ids)

    prompt_list = []
    for p in prompts:
        pwc = schemas.SummaryPromptWithCollections.model_validate(p)
        pwc.linked_collections = collection_map.get(p.id, [])
        pwc.is_owner = p.user_id == user_id
        if p.user_id and p.user_id != user_id:
            owner = users.get(p.user_id)
            if owner:
                pwc.author_name = owner.full_name
                pwc.author_role = owner.role
        if p.shared_by:
            sharer = users.get(p.shared_by)
            if sharer:
                pwc.shared_by_name = sharer.full_name
        prompt_list.append(pwc)
    return prompt_list


@router.get("", response_model=schemas.SummaryPromptList)
def get_prompts(
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
    cursor: str | None = Query(None, description="Opaque cursor from the previous next_cursor"),
    limit: int = Query(100, ge=1, le=1000),
    content_type: str | None = Query(None, description="Filter by content type"),
    include_system: bool = Query(True, description="Include system prompts"),
    include_user: bool = Query(True, description="Include user's custom prompts"),
    include_shared: bool = Query(True, description="Include shared prompts from other users"),
) -> Any:
    """
    Retrieve summary prompts with filtering and pagination.

    This endpoint allows users to fetch both system-provided prompts and their own
    custom prompts for AI summarization. Results can be filtered by content type
    and paginated for efficient retrieval.

    Args:
        db: Database session dependency
        current_user: Current authenticated user
        cursor: The previous page's ``next_cursor`` (keyset paging; omit for the first page)
        limit: Maximum number of prompts to return (default: 100, max: 1000)
        content_type: Optional filter by content type (any of
                     ``SELECTABLE_CONTENT_TYPES`` or ``speaker_identification``)
        include_system: Whether to include system-provided default prompts
        include_user: Whether to include user's custom prompts

    Returns:
        SummaryPromptList: One keyset page of prompts and the cursor after it

    Raises:
        HTTPException: If database query fails
    """
    current_user = ctx.user
    # Build filter conditions
    conditions = []

    if content_type:
        conditions.append(models.SummaryPrompt.content_type == content_type)

    # Filter by ownership
    ownership_conditions: list[ColumnElement[bool]] = []
    if include_system:
        ownership_conditions.append(models.SummaryPrompt.is_system_default.is_(True))
    if include_user:
        ownership_conditions.append(
            and_(
                models.SummaryPrompt.user_id == current_user.id,
                not_(models.SummaryPrompt.is_system_default),
            )
        )
    if include_shared:
        ownership_conditions.append(_shared_in_tenant(ctx))

    if ownership_conditions:
        conditions.append(or_(*ownership_conditions))

    # Only active prompts
    conditions.append(models.SummaryPrompt.is_active.is_(True))

    prompts, next_cursor = list_prompts_page(db, conditions, cursor, limit)

    collection_map = _linked_collections_by_prompt(db, [p.id for p in prompts], current_user.id)
    prompt_list = _with_collections_and_authors(db, prompts, collection_map, current_user.id)

    return schemas.SummaryPromptList(
        prompts=prompt_list,
        limit=limit,
        next_cursor=next_cursor,
        has_next=next_cursor is not None,
    )


@router.get("/by-content-type/{content_type}", response_model=schemas.ContentTypePromptsResponse)
def get_prompts_by_content_type(
    content_type: str,
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
) -> Any:
    """
    Get prompts organized by content type with active prompt indication.

    This endpoint provides a structured view of prompts for a specific content type,
    separating system prompts from user-created prompts, and indicating which
    prompt is currently active for the user.

    Args:
        content_type: The content type to filter by ('meeting', 'interview', etc.)
        db: Database session dependency
        current_user: Current authenticated user

    Returns:
        ContentTypePromptsResponse: Organized prompts with active prompt ID

    Raises:
        HTTPException: If content_type is invalid or database query fails
    """
    current_user = ctx.user
    # SELECTABLE_CONTENT_TYPES leaves out "speaker_identification": a system prompt for an
    # internal pipeline step, not a summarization style a user picks per file.
    if content_type not in SELECTABLE_CONTENT_TYPES:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid content type. Must be one of: {sorted(SELECTABLE_CONTENT_TYPES)}",
        )

    system_prompts = prompts_for_content_type(
        db, content_type, models.SummaryPrompt.is_system_default
    )
    user_prompts = prompts_for_content_type(
        db,
        content_type,
        and_(
            models.SummaryPrompt.user_id == current_user.id,
            not_(models.SummaryPrompt.is_system_default),
        ),
    )

    active_prompt_setting = get_active_prompt_setting(db, current_user.id)

    active_prompt_uuid = None
    if active_prompt_setting and active_prompt_setting.setting_value:
        with contextlib.suppress(ValueError, TypeError):
            active_prompt_id = int(active_prompt_setting.setting_value)
            active_prompt = prompt_by_id_matching(db, active_prompt_id, _usable_by(ctx))
            if active_prompt:
                active_prompt_uuid = str(active_prompt.uuid)

    shared_prompts = prompts_for_content_type(db, content_type, _shared_in_tenant(ctx))

    return schemas.ContentTypePromptsResponse(
        content_type=content_type,
        system_prompts=cast(list[schemas.SummaryPrompt], system_prompts),
        user_prompts=cast(list[schemas.SummaryPrompt], user_prompts),
        shared_prompts=cast(list[schemas.SummaryPrompt], shared_prompts),
        active_prompt_id=active_prompt_uuid,
    )


@router.post("", response_model=schemas.SummaryPrompt)
def create_prompt(
    *,
    db: Session = Depends(get_db),
    prompt_in: schemas.SummaryPromptCreate,
    current_user: models.User = Depends(get_current_active_user),
) -> Any:
    """
    Create a new custom summary prompt for the current user.

    Allows users to create personalized prompts for AI summarization. Each user
    is limited to a maximum of 50 custom prompts to prevent abuse.

    Args:
        db: Database session dependency
        prompt_in: The prompt data to create (name, description, prompt_text, etc.)
        current_user: Current authenticated user

    Returns:
        SummaryPrompt: The created prompt object

    Raises:
        HTTPException: If user has reached the prompt limit (50) or creation fails
    """
    # Check if user already has too many prompts
    _assert_under_prompt_limit(db, current_user.id)

    prompt_data = prompt_in.model_dump()
    prompt_data.update({"user_id": current_user.id, "is_system_default": False})

    # Set shared_at timestamp if shared on creation
    if prompt_data.get("is_shared"):
        prompt_data["shared_at"] = datetime.now(UTC)

    prompt = models.SummaryPrompt(**prompt_data)
    db.add(prompt)
    db.commit()
    db.refresh(prompt)
    return prompt


# FastAPI matches in registration order: the static ``/active`` and ``/shared`` paths are
# included before the parameterized ``/{prompt_uuid}`` routes below. This is the original
# single-file order; do not reorder.
router.include_router(prompts_active.router)
router.include_router(prompts_sharing.router)


@router.get("/{prompt_uuid}", response_model=schemas.SummaryPrompt)
def get_prompt(
    prompt_uuid: str,
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
) -> Any:
    """
    Get a specific prompt by UUID
    """
    prompt = get_prompt_by_uuid(db, prompt_uuid)

    # Check access: system prompts are public, shared within the caller's tenant are
    # accessible, others are private
    if not _is_usable(db, prompt, ctx):
        raise HTTPException(status_code=403, detail="Not enough permissions")

    return prompt


@router.put("/{prompt_uuid}", response_model=schemas.SummaryPrompt)
def update_prompt(
    *,
    db: Session = Depends(get_db),
    prompt_uuid: str,
    prompt_in: schemas.SummaryPromptUpdate,
    current_user: models.User = Depends(get_current_active_user),
) -> Any:
    """
    Update a custom summary prompt (user's own prompts only)
    """
    prompt = get_prompt_by_uuid(db, prompt_uuid)

    # Only allow users to update their own custom prompts
    if prompt.is_system_default or prompt.user_id != current_user.id:
        raise HTTPException(
            status_code=403,
            detail="Cannot modify system prompts or other users' prompts",
        )

    update_data = prompt_in.model_dump(exclude_unset=True)
    for field, value in update_data.items():
        setattr(prompt, field, value)

    db.add(prompt)
    db.commit()
    db.refresh(prompt)
    return prompt


@router.delete("/{prompt_uuid}")
def delete_prompt(
    prompt_uuid: str,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_active_user),
) -> Any:
    """
    Delete a custom summary prompt (user's own prompts only)
    """
    prompt = get_prompt_by_uuid(db, prompt_uuid)
    prompt_id = prompt.id

    # Only allow users to delete their own custom prompts
    if prompt.is_system_default or prompt.user_id != current_user.id:
        raise HTTPException(
            status_code=403,
            detail="Cannot delete system prompts or other users' prompts",
        )

    # Clean up ALL users who had this prompt set as active (owner + non-owners for shared)
    clear_active_prompt_settings(db, prompt_id)

    db.delete(prompt)
    db.commit()
    return {"detail": "Prompt deleted successfully"}


@router.post("/{prompt_uuid}/clone", response_model=schemas.SummaryPrompt)
def clone_prompt(
    prompt_uuid: str,
    request: Request,
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
) -> Any:
    """Clone an accessible prompt into the current user's editable library.

    A user may clone a system prompt, a shared prompt, or one of their own
    prompts. The clone is private (not shared), owned by the current user, and
    counts toward the per-user prompt cap.
    """
    current_user = ctx.user
    source = get_prompt_by_uuid(db, prompt_uuid)

    # Access check mirrors the single-prompt GET: system, shared in-tenant, or own only.
    if not _is_usable(db, source, ctx):
        raise HTTPException(status_code=403, detail="Cannot clone other users' private prompts")

    # Clones count toward the per-user cap.
    _assert_under_prompt_limit(db, current_user.id)

    clone = models.SummaryPrompt(
        user_id=current_user.id,
        name=f"{source.name} (copy)",
        description=source.description,
        prompt_text=source.prompt_text,
        content_type=source.content_type,
        tags=list(source.tags or []),
        is_system_default=False,
        is_active=True,
        is_shared=False,
        shared_at=None,
        shared_by=None,
        usage_count=0,
    )
    db.add(clone)
    db.commit()
    db.refresh(clone)

    req_meta = get_request_context(request)
    audit_logger.log(
        event_type=AuditEventType.PROMPT_CLONE,
        outcome=AuditOutcome.SUCCESS,
        user_id=current_user.id,
        username=str(current_user.email),
        source_ip=req_meta["source_ip"],
        user_agent=req_meta["user_agent"],
        organization_id=request_org_id(request),
        details={
            "prompt_uuid": str(clone.uuid),
            "prompt_name": str(clone.name),
            "source_prompt_uuid": str(source.uuid),
            "owner_id": int(source.user_id) if source.user_id else None,
        },
    )

    # The clone is always owned by the caller; reflect that in the response.
    response = schemas.SummaryPrompt.model_validate(clone)
    response.is_owner = True
    return response
