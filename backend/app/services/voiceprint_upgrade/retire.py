"""Retire a ``speakers_v5`` written under another voiceprint identity, so the upgrade re-embeds it.

The engine reports its speaker model and embedding recipe as one identity
(``SPEAKER_EMBEDDING_MODEL.model_revision``); v5 records the identity of its vectors in
``_meta.model_revision`` and every writer refuses vectors of another one
(``opensearch_service/speaker_space``). When the pin moves (a new recipe, FU-25), the stored
vectors belong to the old space: new writes are refused and matching against them is wrong. Boot
detection then calls :func:`retire_stale_v5`, which hands the old vectors to the existing upgrade
as a legacy source instead of adding a second re-embed path:

1. block writes on v5 and clone it to ``speakers_v5_retired`` (the clone API needs a write-blocked
   source and copies segments without re-indexing:
   https://opensearch.org/docs/latest/api-reference/index-apis/clone/), then lift the block on
   both, so erasure can still delete from the copy;
2. delete every document of v5, keeping the index, its mapping and the ``speakers`` alias (no
   window in which a write through the alias could create a concrete index);
3. record the pin in v5 ``_meta`` with ``migrated_from`` = the retired index.

The upgrade run then reads the retired index like ``speakers_v4`` (the same 256-d WeSpeaker
layout), re-embeds every in-scope speaker from its media into v5, and its finish step deletes the
retired index with the other legacy ones. Each step is idempotent: a crash between them is
resumed by the next boot.
"""

from __future__ import annotations

import logging
from typing import Any

from app.core.embedding_models import SPEAKER_EMBEDDING_MODEL
from app.core.embedding_models import get_speaker_index_v5
from app.core.embedding_models import get_speaker_index_v5_retired
from app.services.opensearch_service.indices import update_speaker_index_meta
from app.services.voiceprint_upgrade import source_index

logger = logging.getLogger(__name__)

#: ``index.blocks.write`` set to ``None`` removes the setting (the clone copies the source's).
_UNBLOCK = {"index.blocks.write": None}


def _stored_revision(client: Any, index: str) -> str | None:
    mapping = client.indices.get_mapping(index=index)
    first: dict[str, Any] = next(iter(mapping.values()), {})
    meta = first.get("mappings", {}).get("_meta", {}) or {}
    revision = meta.get("model_revision")
    return str(revision) if revision else None


def retire_stale_v5() -> str | None:
    """Move a v5 written under another identity to the retired index; return its name if so.

    Nothing happens (``None``) when v5 does not exist, records no revision (the writers fill in
    the pin), or already records the pin.

    Raises:
        SourceIndexError: OpenSearch is not configured.
        opensearchpy.exceptions.OpenSearchException: A request failed; the next boot retries.
    """
    pin = SPEAKER_EMBEDDING_MODEL.model_revision
    client = source_index.client()
    v5, retired = get_speaker_index_v5(), get_speaker_index_v5_retired()
    if pin is None or not client.indices.exists(index=v5):
        return None
    stored = _stored_revision(client, v5)
    if stored is None or stored == pin:
        return None
    if client.indices.exists(index=retired):
        # A crash after the clone, or a second recipe change while a run is open: the copy
        # already holds the oldest vectors, which is what the run re-embeds from.
        logger.warning("Voiceprints: %s exists; emptying %s written under %s", retired, v5, stored)
    else:
        client.indices.put_settings(index=v5, body={"index.blocks.write": True})
        try:
            client.indices.clone(index=v5, target=retired, body={"settings": _UNBLOCK})
        finally:
            client.indices.put_settings(index=v5, body=_UNBLOCK)
        client.indices.put_settings(index=retired, body=_UNBLOCK)
        logger.info("Voiceprints: copied %s (written under %s) to %s", v5, stored, retired)
    client.delete_by_query(
        index=v5, body={"query": {"match_all": {}}}, refresh=True, conflicts="proceed"
    )
    update_speaker_index_meta(
        {
            "model_revision": pin,
            "model_sha256": SPEAKER_EMBEDDING_MODEL.model_sha256,
            "math": None,
            "engine_version": None,
            "migrated_from": retired,
            "retired_revision": stored,
        }
    )
    logger.info("Voiceprints: %s now records %s; the upgrade re-embeds from %s", v5, pin, retired)
    return retired
