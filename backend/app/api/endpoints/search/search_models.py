"""Embedding and neural search model administration endpoints."""

import logging
from typing import Any

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Path
from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field

from app.api.deps_context import get_current_context
from app.api.endpoints.auth import get_current_active_user
from app.api.endpoints.auth import get_current_admin_user
from app.core.config import settings
from app.core.embedding_models import OPENSEARCH_EMBEDDING_MODELS
from app.models.user import User
from app.schemas.search_neural_models import NeuralModelsResponse
from app.services.access.request_context import RequestContext

logger = logging.getLogger(__name__)

router = APIRouter()


class NeuralModelAction(BaseModel):
    """The outcome of registering, deploying or undeploying one neural model."""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "status": "registered",
                "model_id": "Xk3p9ZkBq1",
                "model_name": "huggingface/sentence-transformers/all-MiniLM-L6-v2",
            }
        }
    )

    status: str = Field(
        description="registered, already_registered, deployed, already_deployed or undeployed."
    )
    model_id: str = Field(description="OpenSearch ML model id.")
    model_name: str


_ADMIN_RESPONSES: dict[int | str, dict[str, Any]] = {
    401: {"description": "No valid session or token."},
    403: {"description": "The caller is not an administrator, or the scope is not the deployment."},
    500: {
        "description": "OpenSearch refused the operation or the bounded wait ran out; see its logs."
    },
    503: {"description": "The OpenSearch ML model registry could not be read."},
}


def _require_known_model(model_name: str) -> None:
    """400 unless ``model_name`` is a key of the registry this build offers.

    One check for register, deploy and undeploy, so an operator cannot reach an arbitrary
    model OpenSearch happens to hold through these routes.
    """
    if model_name not in OPENSEARCH_EMBEDDING_MODELS:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown model: {model_name}. Available: {list(OPENSEARCH_EMBEDDING_MODELS)}",
        )


def switch_model(model_name: str, triggered_by: int) -> dict[str, Any]:
    """Run the model switch and turn its two refusals into HTTP status codes.

    The switch itself is business logic and lives in
    ``services/search/model_switch.py``; this is the response-shaping half.
    ``409`` rather than ``400`` for an undeployed model because the request is
    well-formed — the *deployment* is not in a state that can honour it, and the
    remedy (register, then deploy) is named in the detail.

    ``503`` for a dispatch failure is the one that reports a **half-applied**
    switch: the settings, pipeline and index mapping have already changed, and
    only the re-embed failed to queue. It is an error rather than a partial
    success on purpose — the resulting index is exactly the mixed vector space
    #437 exists to prevent, and the detail says so.

    Args:
        model_name: A key of ``OPENSEARCH_EMBEDDING_MODELS``.
        triggered_by: User id performing the switch.

    Returns:
        The service's result dict.

    Raises:
        HTTPException: 400 unknown model, 409 model not registered *and*
            deployed or a rebuild already running, 503 the rebuild could not be queued.
    """
    from app.services.search.chunk_rebuild_run import RebuildConflictError
    from app.services.search.model_switch import EmbeddingModelNotDeployedError
    from app.services.search.model_switch import ReindexDispatchError
    from app.services.search.model_switch import UnknownEmbeddingModelError
    from app.services.search.model_switch import apply_embedding_model_switch

    try:
        return apply_embedding_model_switch(model_name, triggered_by)
    except UnknownEmbeddingModelError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except (EmbeddingModelNotDeployedError, RebuildConflictError) as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except ReindexDispatchError as e:
        logger.error(f"Model switch rebuild could not be queued: {e}")
        raise HTTPException(status_code=503, detail=str(e)) from e


@router.get("/models/neural")
def get_neural_models(
    ctx: RequestContext = Depends(get_current_context),
) -> NeuralModelsResponse:
    """Get available OpenSearch neural search models with deployment status.

    Returns both the model registry and current deployment state. ``semantic_available``
    is the search path's own decision for the caller's embedding space, so the search page
    badge agrees with what ``GET /search`` does; ``active_model_id`` only describes the
    ML Commons model, which an app-side embedding provider never registers.

    Returns:
        The models list, neural_enabled flag, active model info and semantic_available.
    """
    from app.services.search.hybrid_search_service import HybridSearchService
    from app.services.search.ml_model_service import get_ml_model_service
    from app.services.search.space_routing import resolve

    ml_service = get_ml_model_service()

    # Get registered/deployed models from OpenSearch
    deployed_models = ml_service.list_models()
    deployed_by_name = {m["name"]: m for m in deployed_models}

    # Build model list from registry with deployment status
    models = []
    for model_name, info in OPENSEARCH_EMBEDDING_MODELS.items():
        deployed_info = deployed_by_name.get(model_name, {})
        models.append(
            {
                "model_name": model_name,
                "display_name": info["name"],
                "dimension": info["dimension"],
                "size_mb": info["size_mb"],
                "languages": info["languages"],
                "description": info["description"],
                "default": info.get("default", False),
                "registered": bool(deployed_info.get("model_id")),
                "deployed": deployed_info.get("deployed", False),
                "model_id": deployed_info.get("model_id"),
                "state": deployed_info.get("state", "NOT_REGISTERED"),
            }
        )

    # Get active model
    active_model_id = ml_service.get_active_model_id()
    active_model_name = None
    if active_model_id:
        for m in deployed_models:
            if m.get("model_id") == active_model_id:
                active_model_name = m.get("name")
                break

    return NeuralModelsResponse(
        neural_enabled=settings.OPENSEARCH_NEURAL_SEARCH_ENABLED,
        models=models,
        active_model_id=active_model_id,
        active_model_name=active_model_name,
        semantic_available=HybridSearchService().semantic_available_for(resolve(ctx.org_id)),
    )


@router.post(
    "/models/neural/{model_name:path}/register",
    response_model=NeuralModelAction,
    summary="Register a neural search model",
    responses={
        **_ADMIN_RESPONSES,
        400: {"description": "The model name is not one this build offers."},
    },
)
def register_neural_model(
    model_name: str = Path(max_length=256),
    ctx: RequestContext = Depends(get_current_context),
    current_user: User = Depends(get_current_admin_user),
) -> NeuralModelAction:
    """Register a neural model in OpenSearch.

    Downloads and registers the model from HuggingFace. This may take
    several minutes depending on model size. The wait is bounded at 300 seconds
    (``_REGISTRATION_MAX_WAIT``); when it runs out the answer is 500, and the
    registration may still finish in OpenSearch, so call the route again to find it.

    Args:
        model_name: Full model name from OPENSEARCH_EMBEDDING_MODELS.
        ctx: Request context (user, tenant and role).
        current_user: The authenticated user.

    Returns:
        Dict with registration status and model_id.
    """
    ctx.bypass.require_deployment_scope("Registering a neural model")
    _require_known_model(model_name)

    from app.services.search.ml_model_service import get_ml_model_service

    ml_service = get_ml_model_service()

    # Check if already registered
    existing_id = ml_service.find_model_by_name(model_name)
    if existing_id:
        return NeuralModelAction(
            status="already_registered", model_id=existing_id, model_name=model_name
        )

    # Register the model
    model_info = OPENSEARCH_EMBEDDING_MODELS[model_name]
    model_id = ml_service.register_model(
        model_name=model_name,
        model_format=str(model_info.get("model_format", "TORCH_SCRIPT")),
        description=str(model_info.get("description", "")),
    )

    if not model_id:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to register model {model_name}. Check OpenSearch logs.",
        )

    logger.info(f"Registered neural model {model_name} as {model_id}")

    return NeuralModelAction(status="registered", model_id=model_id, model_name=model_name)


@router.post(
    "/models/neural/{model_name:path}/deploy",
    response_model=NeuralModelAction,
    summary="Deploy a neural search model",
    responses={
        **_ADMIN_RESPONSES,
        400: {"description": "The model name is not one this build offers."},
        404: {"description": "The model is not registered yet."},
    },
)
def deploy_neural_model(
    model_name: str = Path(max_length=256),
    ctx: RequestContext = Depends(get_current_context),
    current_user: User = Depends(get_current_admin_user),
) -> NeuralModelAction:
    """Deploy a registered neural model for inference.

    The model must be registered first. Deployment loads the model into
    memory for fast inference.

    Args:
        model_name: Full model name from OPENSEARCH_EMBEDDING_MODELS.
        ctx: Request context (user, tenant and role).
        current_user: The authenticated user.

    Returns:
        Dict with deployment status.
    """
    ctx.bypass.require_deployment_scope("Deploying a neural model")
    _require_known_model(model_name)
    from app.services.search.ml_model_service import get_ml_model_service

    ml_service = get_ml_model_service()

    # Find the model
    model_id = ml_service.find_model_by_name(model_name)
    if not model_id:
        raise HTTPException(
            status_code=404,
            detail=f"Model {model_name} not registered. Register it first.",
        )

    # Check if already deployed
    status = ml_service.get_model_status(model_id)
    if status.get("deployed"):
        return NeuralModelAction(
            status="already_deployed", model_id=model_id, model_name=model_name
        )

    # Deploy the model
    if not ml_service.deploy_model(model_id):
        raise HTTPException(
            status_code=500,
            detail=f"Failed to deploy model {model_name}. Check OpenSearch logs.",
        )

    logger.info(f"Deployed neural model {model_name} ({model_id})")

    return NeuralModelAction(status="deployed", model_id=model_id, model_name=model_name)


@router.post(
    "/models/neural/{model_name:path}/undeploy",
    response_model=NeuralModelAction,
    summary="Undeploy a neural search model",
    responses={
        **_ADMIN_RESPONSES,
        400: {"description": "The model name is not one this build offers."},
        404: {"description": "The model is not registered."},
    },
)
def undeploy_neural_model(
    model_name: str = Path(max_length=256),
    ctx: RequestContext = Depends(get_current_context),
    current_user: User = Depends(get_current_admin_user),
) -> NeuralModelAction:
    """Undeploy a neural model to free memory.

    The model remains registered and can be redeployed later.

    Args:
        model_name: Full model name from OPENSEARCH_EMBEDDING_MODELS.
        ctx: Request context (user, tenant and role).
        current_user: The authenticated user.

    Returns:
        Dict with undeploy status.
    """
    ctx.bypass.require_deployment_scope("Undeploying a neural model")
    _require_known_model(model_name)
    from app.services.search.ml_model_service import get_ml_model_service

    ml_service = get_ml_model_service()

    # Find the model
    model_id = ml_service.find_model_by_name(model_name)
    if not model_id:
        raise HTTPException(
            status_code=404,
            detail=f"Model {model_name} not registered.",
        )

    if not ml_service.undeploy_model(model_id):
        raise HTTPException(
            status_code=500,
            detail=f"Failed to undeploy model {model_name}.",
        )

    # Reset neural search state since active model may have changed
    from app.services.search.hybrid_search_service import reset_neural_search_state

    reset_neural_search_state()

    logger.info(f"Undeployed neural model {model_name} ({model_id})")

    return NeuralModelAction(status="undeployed", model_id=model_id, model_name=model_name)


@router.get("/models/neural/status")
def get_neural_search_status(
    current_user: User = Depends(get_current_active_user),
) -> dict[str, Any]:
    """Get the current neural search status.

    Returns:
        Dict with neural search enabled flag, active model, pipeline status, and
        the ``embedding_provenance`` survey — the one query that answers whether
        the index is a single comparable vector space (issue #437). It lives here
        rather than in ``POST /search/repair-indices`` because that endpoint's
        machinery is close/reopen/force-merge, which cannot repair a mixed vector
        space; reporting it there would imply the repair had addressed it. Only a
        reindex does, and this is the endpoint an operator reads before deciding
        to run one.

        Also carries ``chunks_index_knn`` — a real kNN query against the index,
        not a configuration read. Every other field here can report perfect
        health while the vector segments are corrupt and *every* semantic query
        answers 503, because they describe the pipeline, the model registry and a
        ``terms`` aggregation, none of which touch the HNSW graph (issue #540).

        And ``bootstrap`` — the self-heal's own state (issue #625): whether the beat task
        is currently degraded, its attempt count, last error and next retry time, plus a
        report-only ``text_only_chunk_files`` count (no auto re-embed; see #626).
    """
    from app.services.opensearch_service import probe_knn_health_cached
    from app.services.search.embedding_provenance import survey_embedding_models
    from app.services.search.ml_model_service import get_ml_model_service
    from app.services.search.model_switch import provenance_payload
    from app.services.search.neural_bootstrap import bootstrap_status
    from app.services.search.pipelines import is_neural_pipeline_available

    ml_service = get_ml_model_service()
    active_model_id = ml_service.get_active_model_id()

    # Get active model details
    active_model_name = None
    active_model_info = None
    if active_model_id:
        status = ml_service.get_model_status(active_model_id)
        active_model_name = status.get("name")
        if active_model_name and active_model_name in OPENSEARCH_EMBEDDING_MODELS:
            active_model_info = OPENSEARCH_EMBEDDING_MODELS[active_model_name]

    knn_probe = probe_knn_health_cached(settings.OPENSEARCH_CHUNKS_INDEX)

    return {
        "neural_enabled": settings.OPENSEARCH_NEURAL_SEARCH_ENABLED,
        "neural_pipeline_available": is_neural_pipeline_available(),
        "active_model_id": active_model_id,
        "active_model_name": active_model_name,
        "active_model_dimension": active_model_info["dimension"] if active_model_info else None,
        "pipeline_name": settings.OPENSEARCH_NEURAL_PIPELINE,
        "embedding_provenance": provenance_payload(survey_embedding_models()),
        "bootstrap": bootstrap_status(),
        "chunks_index_knn": {
            "index": settings.OPENSEARCH_CHUNKS_INDEX,
            "status": knn_probe.status,
            "healthy": knn_probe.is_serviceable,
            "detail": knn_probe.detail,
            "latency_ms": knn_probe.latency_ms,
        },
    }
