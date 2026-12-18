"""Chat pre-flight budget answers: the context-size estimate and the reply-token budget.

Both advise the model picker and the settings panel; neither touches a message.
"""

from __future__ import annotations

import logging
from typing import Literal

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Query
from sqlalchemy.orm import Session

from app.api.deps_context import get_current_context
from app.api.endpoints.chat.common import resolve_chat_llm
from app.api.endpoints.chat.common import resolve_llm_config_id
from app.core.constants.llm import LLM_CONTEXT_WINDOW_MAX
from app.core.constants.llm import LLM_CONTEXT_WINDOW_MIN
from app.core.enums import LLMTask
from app.db.base import get_db
from app.schemas.chat import MAX_ANSWER_TOKENS_REQUEST
from app.schemas.chat import AnswerBudget
from app.schemas.chat import ChatScope
from app.schemas.chat import ContextEstimate
from app.services.access.request_context import RequestContext
from app.services.chat.context_resolver import count_scope_files
from app.services.chat.prompt_budget import resolve_answer_tokens
from app.services.chat.settings import apply_tenant_limits
from app.services.chat.settings import get_chat_settings
from app.services.llm.llm_service import LLMConfigurationError
from app.services.llm.llm_service import LLMService
from app.services.llm.llm_settings_outage import llm_settings_outage_as_503

logger = logging.getLogger(__name__)

router = APIRouter()

# Rough tokens-per-file estimate for the context sizing hint (a typical
# transcript chunk set, not the full transcript — chat retrieves excerpts).
_ESTIMATED_TOKENS_PER_FILE = 700


def _estimate_warning_level(pct: float | None) -> Literal["ok", "warn", "over", "unknown"]:
    """Bucket a context-usage percentage; ``None`` (no known window) is its own level."""
    if pct is None:
        return "unknown"
    if pct < 70:
        return "ok"
    return "warn" if pct < 100 else "over"


@router.post("/context/estimate", response_model=ContextEstimate)
def estimate_context(
    body: ChatScope,
    assumed_context_window: int | None = Query(
        default=None, ge=LLM_CONTEXT_WINDOW_MIN, le=LLM_CONTEXT_WINDOW_MAX
    ),
    llm_config_uuid: str | None = Query(default=None, max_length=64),
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
) -> ContextEstimate:
    """Estimate how much of the model's context a selection would occupy.

    Advisory only — the prompt builder enforces the real budget. This exists so
    the picker can warn before someone selects 400 recordings.

    When the caller has no usable model the window is unknown, and the response
    says so (``context_window`` null, ``warning_level`` ``unknown``) rather than
    measuring against a guess. ``assumed_context_window`` lets an API caller choose
    a window for that case; it is ignored whenever a model window is known.

    ``llm_config_uuid`` is the conversation's pinned model, the one its turns use; omitted
    means the account default (the same choice ``_prepare_turn`` and ``answer-budget`` make).
    A config the caller may not use is a 404.
    """
    config_id = resolve_llm_config_id(db, ctx, llm_config_uuid)
    file_count = count_scope_files(db, ctx, body)
    window: int | None = None
    source: Literal["model", "assumed", "unknown"] = "unknown"
    unknown_reason: Literal["llm_not_configured", "llm_config_unusable"] | None = None
    with llm_settings_outage_as_503():
        try:
            llm = (
                LLMService.create_from_config_id(ctx.user.id, config_id)
                if config_id is not None
                else LLMService.create_from_settings(
                    user_id=ctx.user.id, raise_on_unusable=True, task=LLMTask.CHAT
                )
            )
        except LLMConfigurationError:
            llm = None
            unknown_reason = "llm_config_unusable"
        else:
            unknown_reason = None if llm else "llm_not_configured"
    if llm is not None:
        window, source = llm.user_context_window, "model"
    else:
        # Reason code and user id only: the log must never carry scope or model details.
        logger.warning(
            "Context estimate for user %s has no known context window (%s)%s",
            ctx.user.id,
            unknown_reason,
            "; using the caller's assumed window" if assumed_context_window else "",
        )
        if assumed_context_window:
            window, source = assumed_context_window, "assumed"

    estimated = file_count * _ESTIMATED_TOKENS_PER_FILE
    pct = round(estimated / window * 100, 1) if window else None

    return ContextEstimate(
        file_count=file_count,
        estimated_tokens=estimated,
        context_window=window,
        context_window_source=source,
        context_window_unknown_reason=unknown_reason,
        pct=pct,
        warning_level=_estimate_warning_level(pct),
    )


@router.get("/answer-budget", response_model=AnswerBudget)
def answer_budget(
    llm_config_uuid: str | None = Query(default=None, max_length=64),
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
) -> AnswerBudget:
    """Report the reply budget a turn would use, for the chat settings panel.

    ``llm_config_uuid`` is the conversation's pinned model; omitted means the
    account default — the same choice ``_prepare_turn`` makes. Both numbers come
    from ``resolve_answer_tokens`` with the same inputs the stream passes, so the
    panel can never advertise a default the turn does not actually send.

    Raises:
        HTTPException: 404 for a config the caller may not use, 400 when no LLM
            is configured, 503 when the LLM settings cannot be read.
    """
    chat_settings = apply_tenant_limits(get_chat_settings(db), ctx.org_id)
    config_id = resolve_llm_config_id(db, ctx, llm_config_uuid)
    llm = resolve_chat_llm(ctx.user.id, config_id)
    if llm is None:
        raise HTTPException(status_code=400, detail="No LLM is configured.")

    def resolve(requested: int | None) -> int:
        return resolve_answer_tokens(
            requested=requested,
            tenant_ceiling=chat_settings.max_output_tokens,
            default_tokens=llm.response_tokens,
            context_window=llm.user_context_window,
        )

    return AnswerBudget(
        default_tokens=resolve(None),
        max_tokens=resolve(MAX_ANSWER_TOKENS_REQUEST),
        context_window=llm.user_context_window,
    )
