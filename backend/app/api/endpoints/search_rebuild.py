"""Admin control of the versioned chunk-index rebuild (#1232 Lane A): status, start, cancel,
roll back, finish.

Thin handlers over ``services/search/chunk_rebuild*.py``; the long work (copying the corpus,
catch-up, verify, swap, rollback) is Celery work in ``tasks/chunk_rebuild_task.py``. The gate is
the reindex gate (#627): ``get_current_admin_user`` plus the deployment-scope right, because a
rebuild re-embeds every tenant's corpus.
"""

import logging
from typing import Any
from typing import Literal

from fastapi import APIRouter
from fastapi import Body
from fastapi import Depends
from fastapi import HTTPException
from opensearchpy.exceptions import OpenSearchException

from app.api.deps_context import get_current_context
from app.api.endpoints.auth import get_current_admin_user
from app.models.user import User
from app.services.request_context import RequestContext
from app.services.search import chunk_index_topology as topology
from app.services.search import chunk_rebuild
from app.services.search import chunk_rebuild_run as runs
from app.services.search.chunk_rebuild_run import RebuildConflictError
from app.services.search.chunk_rebuild_run import RebuildState

logger = logging.getLogger(__name__)

router = APIRouter()

_UNAVAILABLE = "The search index could not be read. Check that OpenSearch is running."


def _require_run(state: RebuildState) -> runs.RebuildRun:
    run = runs.active_run()
    if run is None or run.state != state.value:
        raise HTTPException(status_code=409, detail="No search index rebuild is in that state.")
    return run


@router.get("/rebuild")
def rebuild_status(
    ctx: RequestContext = Depends(get_current_context),
    current_user: User = Depends(get_current_admin_user),
) -> dict[str, Any]:
    """The chunk-plane topology as the cluster reports it, and the active run if any."""
    ctx.bypass.require_deployment_scope("Rebuilding the search index")
    from app.services.search.index_health import backfill_pending

    try:
        current = topology.describe()
        spec = topology.live_spec()
        pending = backfill_pending()
    except OpenSearchException as e:
        logger.warning(f"Could not read the chunk index topology: {e}")
        raise HTTPException(status_code=503, detail=_UNAVAILABLE) from e
    run = runs.active_run()
    return {
        "legacy": current.legacy,
        # The vector space the live index records in its _meta (None before the migration).
        "live_spec": topology.spec_to_meta(spec) if spec else None,
        "live_index": current.live_index,
        "write_index": current.write_index,
        "retained_indices": list(current.retained_indices),
        # True while the live index lacks a mapping step that only a copy rebuild brings.
        "backfill_pending": pending,
        "run": run.to_public() if run else None,
        "recent_runs": [r.to_public() for r in runs.recent_runs(10)],
    }


@router.post("/rebuild", status_code=202)
def start_rebuild(
    model_name: str | None = Body(None, embed=True),
    strategy: Literal["rebuild", "copy"] = Body("rebuild", embed=True),
    ctx: RequestContext = Depends(get_current_context),
    current_user: User = Depends(get_current_admin_user),
) -> dict[str, Any]:
    """Rebuild every transcript into a new index (optionally with another model), then swap.

    Search keeps answering from the current index until the swap; the previous index stays
    for ``SEARCH_INDEX_ROLLBACK_RETENTION_HOURS``. ``strategy="copy"`` applies a mapping change
    to the current index and the current model without re-embedding (vectors are kept); it
    takes no ``model_name``.
    """
    ctx.bypass.require_deployment_scope("Rebuilding the search index")
    if strategy == "copy":
        if model_name is not None:
            raise HTTPException(
                status_code=400, detail="A copy rebuild keeps the current model; omit model_name."
            )
        return _start_copy(current_user.id)
    from app.services.search.model_switch import EmbeddingModelNotDeployedError
    from app.services.search.model_switch import ReindexDispatchError
    from app.services.search.model_switch import UnknownEmbeddingModelError
    from app.services.search.model_switch import apply_embedding_model_switch
    from app.services.search.settings_service import get_search_embedding_model

    try:
        return apply_embedding_model_switch(
            model_name or get_search_embedding_model(), current_user.id
        )
    except UnknownEmbeddingModelError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except (EmbeddingModelNotDeployedError, RebuildConflictError) as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except ReindexDispatchError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e


def _start_copy(user_id: int) -> dict[str, Any]:
    """Queue a copy-mode rebuild of the live index with the model it already has.

    The current model must still be servable: the files written while the copy runs are
    re-embedded by the catch-up.
    """
    from app.services.search.model_switch import EmbeddingModelNotDeployedError
    from app.services.search.model_switch import UnknownEmbeddingModelError
    from app.services.search.model_switch import validate_switch
    from app.services.search.settings_service import get_search_embedding_model
    from app.tasks.chunk_rebuild_task import start_chunk_rebuild_task

    try:
        if runs.active_run_id() is not None:
            raise RebuildConflictError(
                "A search index rebuild is in progress or inside its rollback window. "
                "Finish or roll it back first."
            )
        model_name = get_search_embedding_model()
        task = start_chunk_rebuild_task.delay(
            model_name=model_name,
            ml_model_id=validate_switch(model_name),
            triggered_by=user_id,
            kind=runs.RUN_KIND_COPY,
        )
        return {"model_name": model_name, "kind": runs.RUN_KIND_COPY, "rebuild_task_id": task.id}
    except UnknownEmbeddingModelError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except (EmbeddingModelNotDeployedError, RebuildConflictError) as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except Exception as e:
        # The broker exception can quote a credential-bearing URL (#891): logged, not returned.
        logger.exception("Could not queue the copy rebuild")
        raise HTTPException(
            status_code=503, detail="The rebuild could not be queued. Restore the broker."
        ) from e


@router.post("/rebuild/cancel")
def cancel_rebuild(
    ctx: RequestContext = Depends(get_current_context),
    current_user: User = Depends(get_current_admin_user),
) -> dict[str, Any]:
    """Stop a rebuild that is still building; its half-built index is deleted."""
    ctx.bypass.require_deployment_scope("Rebuilding the search index")
    run = _require_run(RebuildState.BUILDING)
    try:
        chunk_rebuild.cancel(run)
    except OpenSearchException as e:
        logger.error(f"Cancelling rebuild {run.run_id} failed: {e}")
        raise HTTPException(status_code=503, detail=_UNAVAILABLE) from e
    return {"status": "cancelled", "run_id": run.run_id}


@router.post("/rebuild/rollback", status_code=202)
def rollback_rebuild(
    ctx: RequestContext = Depends(get_current_context),
    current_user: User = Depends(get_current_admin_user),
) -> dict[str, Any]:
    """Queue a swap back to the previous index (inside the rollback window only)."""
    ctx.bypass.require_deployment_scope("Rebuilding the search index")
    from app.tasks.chunk_rebuild_task import rollback_chunk_rebuild_task

    run = _require_run(RebuildState.SWAPPED)
    try:
        task_id = rollback_chunk_rebuild_task.delay(run.run_id).id
    except Exception as e:
        # The broker exception can quote a credential-bearing URL (#891): logged, not returned.
        logger.exception("Could not queue the search index rollback")
        raise HTTPException(
            status_code=503, detail="The rollback could not be queued. Restore the broker."
        ) from e
    return {"status": "queued", "run_id": run.run_id, "task_id": task_id}


@router.post("/rebuild/finish")
def finish_rebuild(
    ctx: RequestContext = Depends(get_current_context),
    current_user: User = Depends(get_current_admin_user),
) -> dict[str, Any]:
    """End the rollback window now: delete the previous index (audited)."""
    ctx.bypass.require_deployment_scope("Rebuilding the search index")
    run = _require_run(RebuildState.SWAPPED)
    try:
        chunk_rebuild.retire_previous(run, actor=current_user.id)
    except OpenSearchException as e:
        logger.error(f"Retiring {run.source_index} failed: {e}")
        raise HTTPException(status_code=503, detail=_UNAVAILABLE) from e
    return {"status": "retired", "index": run.source_index}
