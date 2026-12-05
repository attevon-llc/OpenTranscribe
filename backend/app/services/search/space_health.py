"""Startup and beat-tick health of every vector space: is the served model the index's (#978).

``docs/design/v080_search_phase2_plan.md`` section 10.3. For the original index family and every
live named space, the identity the live index recorded in ``_meta.embedding`` is compared with
what the configured embedding servers serve (``embeddings/registry.py``). A mismatch is
published (``search_embedding_space_mismatch{space}``, ``registry.mismatched_spaces()``) so that
space is never queried with the wrong model. An unreadable index or database leaves the
previous verdicts in place: "could not ask" must not read as "all clear" or as a new mismatch.

Runs only under an app provider (``remote``): under ``opensearch`` the model lives inside
OpenSearch and there is nothing served to compare.
"""

from __future__ import annotations

import logging

from opensearchpy.exceptions import OpenSearchException
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import settings
from app.services.embeddings import registry
from app.services.embeddings.remote_adapter import parse_urls
from app.services.embeddings.space import SpaceIdentity
from app.services.embeddings.space import identity_from_meta
from app.services.embeddings.truncation import tokenizer_sha256
from app.services.search import chunk_index_topology as topology
from app.services.search import space_queries

logger = logging.getLogger(__name__)


def _live_identity(space_key: str | None) -> SpaceIdentity | None:
    index = topology.live_index(space_key=space_key)
    return identity_from_meta(topology.index_meta(index)) if index else None


def _named_families() -> list[str]:
    from app.db.session_utils import session_scope

    with session_scope() as db:
        return [s.space_key for s in space_queries.spaces_live(db)]


def run_space_checks() -> list[registry.SpaceCheck]:
    """Compare every live index's recorded identity with what is served; publish the verdicts.

    Returns:
        The published checks; empty when nothing was published (no remote URL, or an index or
        the database could not be read).
    """
    urls = parse_urls(settings.SEARCH_EMBEDDING_REMOTE_URLS)
    if not urls:
        return []
    try:
        served = registry.discover(
            urls,
            probe=registry.HttpServerProbe(settings.SEARCH_EMBEDDING_REMOTE_API_KEY),
            tokenizer_sha=tokenizer_sha256,
        )
        checks: list[registry.SpaceCheck] = []
        original = _live_identity(None)
        if original is not None:
            checks.append(registry.check_space(original.space_key(), original, served))
        for space_key in _named_families():
            if topology.live_index(space_key=space_key) is None:
                continue  # no family under this name (the original family's space)
            checks.append(registry.check_space(space_key, _live_identity(space_key), served))
    except (OpenSearchException, SQLAlchemyError):
        logger.warning(
            "Space health check could not read its inputs; verdicts unchanged", exc_info=True
        )
        return []
    registry.publish_checks(checks)
    for check in checks:
        if not check.ok:
            logger.error(
                "Vector space %s: served model mismatch (%s)", check.space_key, check.reason
            )
    return checks
