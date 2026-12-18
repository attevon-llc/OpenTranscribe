"""Per-task LLM connection assignment routes (``/llm-settings/task-assignments``, plan section 15).

Thin: each handler calls one function in ``services/llm_task_assignments.py``.
"""

from typing import Any

from fastapi import APIRouter
from fastapi import Depends
from sqlalchemy.orm import Session

from app import schemas
from app.api.deps_context import get_current_context
from app.core.enums import LLMTask
from app.db.base import get_db
from app.services.access.request_context import RequestContext
from app.services.llm import llm_task_assignments

router = APIRouter()


@router.get("/task-assignments", response_model=schemas.LLMTaskAssignmentsList)
def list_task_assignments(
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
) -> Any:
    """Every task with the caller's assigned connection and the one it resolves to now."""
    return schemas.LLMTaskAssignmentsList(
        assignments=llm_task_assignments.list_assignments(db, ctx.user.id)
    )


@router.put("/task-assignments/{task}", response_model=schemas.LLMTaskAssignmentOut)
def assign_task_connection(
    task: LLMTask,
    body: schemas.LLMTaskAssignmentIn,
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
) -> Any:
    """Assign a connection to a task, or remove the assignment with ``llm_config_uuid: null``.

    404 for a connection the caller may not use; 422 for a remote connection on
    ``redaction_detection``.
    """
    return llm_task_assignments.assign_task(db, ctx.user.id, ctx.org_id, task, body.llm_config_uuid)
