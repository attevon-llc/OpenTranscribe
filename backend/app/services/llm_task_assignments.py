"""Per-task LLM connection assignment: what the API shows and what it accepts (plan section 7.1).

The thin routes in ``api/endpoints/llm_task_assignments.py`` call :func:`list_assignments` and
:func:`assign_task`; every rule is here. The resolver that features use is
``LLMService.create_from_*(task=...)``; this module only reads the same resolution
(``effective_connection_for_user``) so the page and the work can never disagree.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.orm import Session

from app.core.enums import LLMTask
from app.core.exceptions import ResourceNotFoundError
from app.core.exceptions import UnprocessableInputError
from app.schemas.llm_settings import LLMTaskAssignmentOut
from app.services import llm_task_queries
from app.services.llm_config_queries import find_visible_llm_config_by_uuid
from app.services.llm_connection_view import egress_of
from app.services.llm_service import LLMConfigurationError
from app.services.llm_service import LLMService

#: Why a connection cannot serve a task, for the 422 body. Fixed sentences, never exception text.
REMOTE_REFUSED_FOR_REDACTION = (
    "Redaction detection sends raw transcript text to find personal data, so it can only use a "
    "connection that runs on your own network."
)
NOT_FOUND = "LLM configuration not found"


def _describe(
    db: Session, user_id: int, task: LLMTask, assigned: UUID | None
) -> LLMTaskAssignmentOut:
    """One task's row: the assignment and the connection the task resolves to right now."""
    try:
        effective = LLMService.effective_connection_for_user(db, user_id, task)
    except LLMConfigurationError:
        return LLMTaskAssignmentOut(
            task=task, llm_config_uuid=assigned, effective_status="unusable"
        )
    if effective is None:
        return LLMTaskAssignmentOut(task=task, llm_config_uuid=assigned, effective_status="none")
    return LLMTaskAssignmentOut(
        task=task,
        llm_config_uuid=assigned,
        effective_config_uuid=effective.config_uuid,
        effective_egress=egress_of(effective.provider, effective.base_url),
        effective_status="ok",
    )


def list_assignments(db: Session, user_id: int) -> list[LLMTaskAssignmentOut]:
    """Every task, with the user's assignment (if any) and what it resolves to."""
    assigned = llm_task_queries.list_assignments(db, user_id)
    return [_describe(db, user_id, task, assigned.get(task.value)) for task in LLMTask]


def assign_task(
    db: Session, user_id: int, org_id: int | None, task: LLMTask, config_uuid: UUID | None
) -> LLMTaskAssignmentOut:
    """Assign a connection to ``task`` (or remove the assignment with ``None``) and commit.

    Raises:
        ResourceNotFoundError: the connection does not exist or the caller may not use it. One
            answer for both, so the response is not an oracle for other people's connections.
        UnprocessableInputError: ``redaction_detection`` was given a connection that is not
            local (it would send raw transcript text off this deployment).
    """
    if config_uuid is None:
        llm_task_queries.clear_assignment(db, user_id, task)
        db.commit()
        return _describe(db, user_id, task, None)

    config = find_visible_llm_config_by_uuid(db, config_uuid, user_id, org_id)
    if config is None:
        raise ResourceNotFoundError(NOT_FOUND)
    if (
        task is LLMTask.REDACTION_DETECTION
        and egress_of(config.provider, config.base_url) != "local"
    ):
        raise UnprocessableInputError(REMOTE_REFUSED_FOR_REDACTION)
    llm_task_queries.set_assignment(db, user_id, task, config.id)
    db.commit()
    return _describe(db, user_id, task, config_uuid)
