"""Which model a tenant may pick, and which space that pick lands in (#978 SM-A).

The owner's defaults (the search phase 2 design notes):
one embedding model per tenant, and organization admins pick from a platform allow-list. A
selection is accepted only when the model is on the list, is in the catalog, is SERVED by a
configured server (the ``ServedRegistry``), and fits the bound on live spaces. The result is the
pinned identity of the served model, which names the target space.

No database and no HTTP. ``space_queries`` reads the allow-list and the live spaces,
``embeddings.registry`` discovers what is served, and the caller passes both in. The 409 text
the API shows is :data:`REFUSAL_TEXT`, one fixed sentence per reason.
"""

from __future__ import annotations

from collections.abc import Collection
from collections.abc import Sequence
from dataclasses import dataclass

from app.core.config import settings
from app.core.embedding_models import OPENSEARCH_EMBEDDING_MODELS
from app.services.embeddings.factory import hf_repo_id
from app.services.embeddings.factory import spec_for
from app.services.embeddings.registry import ServedRegistry
from app.services.embeddings.space import SpaceIdentity
from app.services.embeddings.space import identity_for
from app.services.embeddings.types import PROVIDER_REMOTE

REASON_UNKNOWN_MODEL = "unknown_model"
REASON_NOT_ALLOWED = "not_allowed"
REASON_NOT_SERVED = "not_served"
REASON_TOO_MANY_SPACES = "too_many_spaces"

REFUSAL_TEXT = {
    REASON_UNKNOWN_MODEL: "That embedding model is not in the catalog.",
    REASON_NOT_ALLOWED: "That embedding model is not on the platform allow-list.",
    REASON_NOT_SERVED: "That embedding model is not served by any configured embedding server.",
    REASON_TOO_MANY_SPACES: "Another vector space would exceed the platform's limit on spaces.",
}


class ModelSelectionRefusedError(ValueError):
    """A tenant's model choice was refused. ``reason`` is one of the ``REASON_*`` codes."""

    def __init__(self, reason: str) -> None:
        """Carry the refusal ``reason`` (a key of ``REFUSAL_TEXT``)."""
        super().__init__(REFUSAL_TEXT[reason])
        self.reason = reason


@dataclass(frozen=True)
class Selection:
    """An accepted choice.

    Attributes:
        model_id: The catalog name picked.
        space_identity: The served model's pinned identity (it names the target space).
        space_key: ``identity.space_key()``.
        needs_new_space: No live space carries this key yet.
    """

    model_id: str
    space_identity: SpaceIdentity
    space_key: str
    needs_new_space: bool


def effective_allow_list(stored: Sequence[str] | None, personal_model: str) -> list[str]:
    """The catalog models an organization admin may pick, in catalog order.

    ``stored`` is the platform admin's list (``None`` = never set). Names outside the catalog
    are dropped. When no list was ever set only the personal scope's model is offered: nothing
    reaches another model until a platform admin allows it.
    """
    wanted = {personal_model} if stored is None else set(stored)
    return [name for name in OPENSEARCH_EMBEDDING_MODELS if name in wanted]


def select_model(
    model_id: str,
    *,
    allow_list: Collection[str],
    served: ServedRegistry,
    live_space_keys: Collection[str],
    max_spaces: int | None = None,
) -> Selection:
    """Validate a tenant's choice and name its space.

    ``max_spaces`` defaults to ``SEARCH_EMBEDDING_MAX_SPACES``, the platform's bound on live
    vector spaces (plan section 10.1); a caller passes its own only to test the bound.

    Raises:
        ModelSelectionRefusedError: the model is unknown, not allowed, not served, or would
            open a space beyond ``max_spaces``.
    """
    bound = settings.SEARCH_EMBEDDING_MAX_SPACES if max_spaces is None else max_spaces
    if model_id not in OPENSEARCH_EMBEDDING_MODELS:
        raise ModelSelectionRefusedError(REASON_UNKNOWN_MODEL)
    if model_id not in allow_list:
        raise ModelSelectionRefusedError(REASON_NOT_ALLOWED)
    wanted = identity_for(spec_for(model_id, PROVIDER_REMOTE))
    identity = served.served_identity(wanted, hf_repo_id(model_id))
    if identity is None:
        raise ModelSelectionRefusedError(REASON_NOT_SERVED)
    key = identity.space_key()
    needs_new_space = key not in live_space_keys
    if needs_new_space and len(live_space_keys) >= bound:
        raise ModelSelectionRefusedError(REASON_TOO_MANY_SPACES)
    return Selection(model_id, identity, key, needs_new_space)
