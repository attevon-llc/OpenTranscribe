"""One-time move of the legacy concrete ``transcript_chunks`` behind the two aliases (#1232 Lane A).

The plan (section 3.2, step 1) builds the first versioned index by re-embedding the whole
corpus. This uses OpenSearch's ``_clone`` instead, which copies an index's segments as hard
links on the same node: same documents, same vectors, seconds instead of a full re-embed, and
no window in which a rewrite reaches only one copy
(https://docs.opensearch.org/latest/api-reference/index-apis/clone/). The source must carry
``index.blocks.write: true`` while it is cloned; a bulk write meeting that block retries
(``indexing/bulk.py``), and the block lasts only for the clone.

Then ONE ``_aliases`` call removes the legacy index and points both aliases at the clone
(``chunk_index_topology.migration_actions``). Because the clone holds every document the legacy
index held, no snapshot is needed as a rollback point: nothing is lost.

The clone's ``_meta`` gains the ``EmbeddingSpec`` of the configured model. That records what
the deployment SAYS it embedded with; ``embedding_provenance.survey_embedding_models`` still
reads the documents themselves and flags a mixed legacy corpus.
"""

from __future__ import annotations

import datetime
import logging

from opensearchpy.exceptions import OpenSearchException

from app.services.opensearch_service import client as _client
from app.services.opensearch_service.alias_swap import apply_alias_actions
from app.services.search import chunk_index_topology as topology
from app.services.search.index_schema import _INDEX_VERSION

logger = logging.getLogger(__name__)

#: How long the clone may take to allocate its primary before the migration gives up.
_CLONE_TIMEOUT = "60s"
#: The client's socket wait, longer than the server-side one above. It must be numeric and
#: must be sent: opensearch-py's Transport pops ``request_timeout``, or failing that
#: ``timeout``, as the SOCKET timeout, so ``timeout="60s"`` alone reached urllib3 as a
#: string and the clone raised before it was sent (``opensearch_service/repair.py`` notes the
#: same trap).
_CLONE_REQUEST_TIMEOUT_S = 90


def migrate_legacy_index() -> str | None:
    """Clone the legacy concrete index into a versioned one and swap the aliases onto it.

    Call under ``opensearch_index_structure_lock``. A no-op once migrated.

    Returns:
        The new live index, or ``None`` when there was nothing to migrate.

    Raises:
        OpenSearchException: a step failed. The legacy index is unfrozen again and stays live.
    """
    from app.services.search.index_admin import current_target_spec

    client = _client.opensearch_client
    if client is None:
        return None
    current = topology.describe(client)
    if not current.legacy:
        return None
    legacy = topology.write_alias()
    meta = topology.index_meta(legacy, client)
    version = int(meta.get("version") or _INDEX_VERSION)
    clone = topology.next_index_name(topology.list_versioned_indices(client), version)

    client.indices.put_settings(index=legacy, body={"index": {"blocks": {"write": True}}})
    try:
        client.indices.clone(
            index=legacy,
            target=clone,
            body={"settings": {"index": {"blocks": {"write": False}}}},
            params={
                "wait_for_active_shards": "1",
                "timeout": _CLONE_TIMEOUT,
                "request_timeout": _CLONE_REQUEST_TIMEOUT_S,
            },
        )
        client.indices.put_mapping(
            index=clone,
            body={
                "_meta": {
                    **meta,
                    "schema_version": version,
                    "created_at": datetime.datetime.now(datetime.UTC).isoformat(),
                    "cloned_from": legacy,
                    "embedding": topology.spec_to_meta(current_target_spec()),
                }
            },
        )
        apply_alias_actions(client, topology.migration_actions(legacy, clone))
    except OpenSearchException:
        logger.exception("Chunk index migration failed; %s stays live", legacy)
        client.indices.put_settings(index=legacy, body={"index": {"blocks": {"write": False}}})
        if client.indices.exists(index=clone):
            client.indices.delete(index=clone)
        raise
    topology.bump_generation()
    logger.info("Migrated chunk index %s -> %s behind both aliases", legacy, clone)
    return clone
