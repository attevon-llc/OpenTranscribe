"""Wire contract of ``GET /api/search/models/neural``."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel
from pydantic import Field


class NeuralModelsResponse(BaseModel):
    """Registry, ML Commons deployment state and whether the caller's search is semantic."""

    neural_enabled: bool
    models: list[dict[str, Any]]
    active_model_id: str | None = Field(
        description="OpenSearch ML Commons model id; null when the embeddings come from an app provider."
    )
    active_model_name: str | None
    semantic_available: bool = Field(
        description="True when a search by this caller runs a semantic leg (the search path's own check)."
    )
