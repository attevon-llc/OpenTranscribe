"""Index creation / bootstrap for the transcript and speaker indices."""

import datetime
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from typing import Literal

from opensearchpy.exceptions import NotFoundError
from opensearchpy.exceptions import OpenSearchException
from opensearchpy.exceptions import RequestError

from app.core import embedding_models
from app.core.config import settings
from app.core.embedding_models import PYANNOTE_EMBEDDING_DIMENSION_V4
from app.core.embedding_models import SENTENCE_TRANSFORMER_DIMENSION
from app.core.embedding_models import SPEAKER_EMBEDDING_DIMENSION
from app.core.embedding_models import get_speaker_index
from app.core.embedding_models import get_speaker_index_v3
from app.core.embedding_models import get_speaker_index_v4
from app.core.embedding_models import get_speaker_index_v5
from app.services.opensearch_service import client as _client
from app.services.opensearch_service.alias_swap import AliasAction
from app.services.opensearch_service.alias_swap import apply_alias_actions
from app.services.opensearch_service.aliases import _count_docs
from app.services.opensearch_service.aliases import invalidate_active_speaker_index_cache
from app.services.opensearch_service.aliases import migrate_to_alias_based_indices
from app.services.opensearch_service.client import CLUSTER_UNAVAILABLE_ERRORS
from app.services.opensearch_service.client import OpenSearchUnavailableError
from app.services.opensearch_service.client import _safe_index_exists
from app.services.search.availability_field import AVAILABILITY_FIELD
from app.services.search.availability_field import AVAILABILITY_MAPPING

logger = logging.getLogger(__name__)


def speaker_index_body(dimension: int, meta: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Settings and mappings of a speaker index: ``speakers_v5`` and, until the voiceprint upgrade
    deletes them, the legacy v3 and v4 (they differ only in ``dimension``).

    Args:
        dimension: The ``knn_vector`` dimension (256 for v5).
        meta: The index ``_meta`` (the model fingerprint, :func:`speaker_index_meta`); omitted for
            a legacy index.
    """
    body: dict[str, Any] = {
        "settings": {"index": {"number_of_shards": 1, "number_of_replicas": 0, "knn": True}},
        "mappings": {
            "properties": {
                "document_type": {"type": "keyword"},
                "speaker_id": {"type": "integer"},
                "speaker_uuid": {"type": "keyword"},
                "profile_id": {"type": "integer"},
                "profile_uuid": {"type": "keyword"},
                "profile_name": {"type": "keyword"},
                "user_id": {"type": "integer"},
                # Tenant scope (cloud-edition seam; absent on personal docs)
                "organization_id": {"type": "integer"},
                # Trash state of the per-file voiceprint's file (#1101)
                AVAILABILITY_FIELD: AVAILABILITY_MAPPING,
                "name": {"type": "keyword"},
                "display_name": {"type": "keyword"},
                "collection_ids": {"type": "integer"},
                "media_file_id": {"type": "integer"},
                "segment_count": {"type": "integer"},
                "speaker_count": {"type": "integer"},
                "created_at": {"type": "date"},
                "updated_at": {"type": "date"},
                "embedding": {
                    "type": "knn_vector",
                    "dimension": dimension,
                    "method": {
                        "name": "hnsw",
                        "space_type": "cosinesimil",
                        "engine": "lucene",
                        "parameters": {"ef_construction": 128, "m": 24},
                    },
                },
            }
        },
    }
    if meta is not None:
        body["mappings"]["_meta"] = dict(meta)
    return body


def _ensure_versioned_speaker_index(index_name: str, dimension: int) -> None:
    """Create a versioned speaker index if it doesn't exist."""
    if not _client.opensearch_client:
        return
    try:
        if _client.opensearch_client.indices.exists(index=index_name):
            return
        _client.opensearch_client.indices.create(
            index=index_name, body=speaker_index_body(dimension)
        )
        logger.info(f"Created versioned speaker index: {index_name} (dim={dimension})")
    except CLUSTER_UNAVAILABLE_ERRORS as e:
        logger.error(f"Error creating speaker index {index_name}: {e}")


def _restore_v3_from_backup(v3_index: str) -> None:
    """Reindex the legacy ``speakers_v3_backup`` into ``speakers_v3`` when empty.

    No-op unless both indices exist, ``v3_index`` is **confirmed** empty, and the
    backup has documents. A count that could not be obtained reads as None, not
    0, so an unreachable cluster never triggers a restore.

    Args:
        v3_index: The concrete v3 speaker index to restore into.
    """
    from app.core.embedding_models import get_speaker_index_v3_backup

    if not _client.opensearch_client:
        return

    v3_backup = get_speaker_index_v3_backup()
    if not (_safe_index_exists(v3_backup) and _safe_index_exists(v3_index)):
        return
    if _count_docs(v3_index) != 0:
        return
    backup_count = _count_docs(v3_backup) or 0
    if backup_count == 0:
        return

    try:
        # Filter: only reindex docs with valid embeddings that match the v3
        # dimension (512). Docs with null embeddings or wrong dimensions would
        # fail knn_vector parsing.
        result = _client.opensearch_client.reindex(
            body={
                "source": {
                    "index": v3_backup,
                    "query": {
                        "bool": {
                            "must": [{"exists": {"field": "embedding"}}],
                            "must_not": [{"term": {"embedding": []}}],
                        }
                    },
                },
                "dest": {"index": v3_index},
            },
            wait_for_completion=True,
        )
    except CLUSTER_UNAVAILABLE_ERRORS as e:
        logger.warning(f"Failed to restore v3 backup: {e}")
        return

    restored = result.get("created", 0) + result.get("updated", 0)
    failures = result.get("failures", [])
    logger.info(
        f"Restored {restored} docs from '{v3_backup}' → '{v3_index}' "
        f"({len(failures)} failures, backup had {backup_count} docs)"
    )
    for f in failures[:3]:
        logger.warning(f"Reindex failure: {f.get('cause', {}).get('reason', f)}")


def transcript_index_body() -> dict[str, Any]:
    """Settings + mapping of the legacy whole-document ``transcripts`` index."""
    return {
        "settings": {
            "index": {"number_of_shards": 1, "number_of_replicas": 0},
            "analysis": {"analyzer": {"default": {"type": "standard"}}},
        },
        "mappings": {
            "properties": {
                "file_id": {"type": "integer"},
                "file_uuid": {"type": "keyword"},
                "user_id": {"type": "integer"},
                # Tenant stamp (#1027): present only on org files, so the
                # personal scope's ``must_not exists`` gate matches the rest.
                "organization_id": {"type": "integer"},
                # Trash state (#1101): readers exclude "trashed", a missing value is live.
                AVAILABILITY_FIELD: AVAILABILITY_MAPPING,
                "content": {"type": "text"},
                "speakers": {"type": "keyword"},
                "tags": {"type": "keyword"},
                "upload_time": {"type": "date"},
                "title": {"type": "text"},
                "embedding": {
                    "type": "knn_vector",
                    "dimension": SENTENCE_TRANSFORMER_DIMENSION,
                },
            }
        },
    }


#: Transcript indices whose tenant mapping was already verified by this process, so
#: the hot ``ensure_indices_exist`` path pays the ``get_mapping`` round trip once.
_tenant_mapping_checked: set[str] = set()

#: Indices whose ``availability`` mapping this process already verified (same reason).
_availability_mapping_checked: set[str] = set()


def ensure_field_mapping(
    client: Any, index_name: str, field_name: str, definition: dict[str, Any]
) -> str:
    """Add ``field_name`` to an existing index that predates it, with an additive ``put_mapping``.

    An index body carries the field, but only a NEW index is created from it; an index from
    before would otherwise get the field only through dynamic mapping, on the first write that
    carries it, typed by guess (a string becomes ``text`` with a ``keyword`` sub-field, a number
    ``long``). Adding a field no document has yet is an additive ``put_mapping`` (OpenSearch docs,
    "Create or update mappings": new fields can be added to an existing index): no reindex and
    no downtime. Documents written before keep no value until they are next written or stamped.

    Args:
        client: OpenSearch client.
        index_name: The index (or an alias of it).
        field_name: The field to ensure.
        definition: Its mapping, e.g. ``{"type": "keyword"}``.

    Returns:
        ``"absent"`` (no such index), ``"added"``, ``"present"``, or ``"present_as_<type>"``
        when dynamic mapping already created the field with another type: left alone, because
        changing a field's type needs a reindex.
    """
    if not client.indices.exists(index=index_name):
        return "absent"
    mapping = client.indices.get_mapping(index=index_name)
    # A read through an alias answers under the concrete index name.
    properties: dict[str, Any] = {}
    for index_mapping in mapping.values():
        properties.update(index_mapping.get("mappings", {}).get("properties", {}))
    field = properties.get(field_name)
    if field is None:
        client.indices.put_mapping(index=index_name, body={"properties": {field_name: definition}})
        logger.info(f"Added the {field_name} mapping to existing index '{index_name}'")
        return "added"
    field_type = field.get("type")
    if field_type == definition.get("type"):
        return "present"
    logger.warning(
        f"Index '{index_name}' maps {field_name} as {field_type!r} (dynamic mapping), "
        f"not {definition.get('type')!r}; left as it is, a reindex would normalise it"
    )
    return f"present_as_{field_type}"


def ensure_transcript_tenant_mapping(client: Any, index_name: str) -> str:
    """Add ``organization_id`` to an existing ``transcripts`` index that predates it (#1115).

    Documents written before the tenant stamp still need ``app.tasks.tenant_backfill_task``.
    An ``organization_id`` created by dynamic mapping (``long``) is left alone: ``term`` and
    ``exists`` still work on it. Returns what :func:`ensure_field_mapping` returns.
    """
    return ensure_field_mapping(client, index_name, "organization_id", {"type": "integer"})


def ensure_availability_mapping(client: Any, index_name: str) -> str:
    """Make sure ``index_name`` maps ``availability`` as a keyword before anything writes it (#1101).

    A write to a field the index does not map creates it dynamically (a string becomes ``text``),
    and a field's type can never change afterwards, so the mapping has to be there first. That is
    the order every availability writer needs: the index may predate the field (an upgraded
    install) and the writer (a restamp in a trash request, the boot reconcile, the beat reconcile)
    can reach it before any indexing call has applied the chunks index's additive step 4.
    Verified once per process per index; an absent index is not recorded, so it is checked again
    once it exists. Returns what :func:`ensure_field_mapping` returns.
    """
    if index_name in _availability_mapping_checked:
        return "present"
    result = ensure_field_mapping(client, index_name, AVAILABILITY_FIELD, AVAILABILITY_MAPPING)
    if result != "absent":
        _availability_mapping_checked.add(index_name)
    return result


def _ensure_availability_mappings(client: Any) -> None:
    """Give the chunks and transcripts indices and every speaker index ``availability`` (#1101).

    The chunks index also gets it through its additive step 4 (``search/index_schema``); doing it
    here as well means the field is in place at startup, before the boot reconcile writes it. The
    step then finds the same definition and only advances the index's ``additive_version``. Each
    index has its own guard so one failure does not skip the rest; a failed index is retried on
    the next call because it is not recorded as checked.
    """
    from app.services.opensearch_service.speaker_maintenance import speaker_embedding_indices

    for index_name in (
        settings.OPENSEARCH_CHUNKS_INDEX,
        settings.OPENSEARCH_TRANSCRIPT_INDEX,
        *speaker_embedding_indices(),
    ):
        try:
            ensure_availability_mapping(client, index_name)
        except CLUSTER_UNAVAILABLE_ERRORS as e:
            logger.error(f"Could not verify the availability mapping of '{index_name}': {e}")


def ensure_indices_exist() -> None:
    """
    Ensure the transcript and speaker indices exist, creating them if necessary.

    Speaker indices use an alias: ``speakers`` points at the concrete ``speakers_v5`` (256-d
    community-1). Legacy ``speakers_v3`` / ``speakers_v4`` are never created here; if they exist
    they are left for the voiceprint upgrade to read and delete.
    """
    if not settings.OPENSEARCH_ENABLED:
        return
    if not _client.opensearch_client:
        logger.warning("OpenSearch client not initialized, skipping index creation")
        return

    try:
        # Create transcript index if it doesn't exist
        if not _client.opensearch_client.indices.exists(index=settings.OPENSEARCH_TRANSCRIPT_INDEX):
            transcript_index_config = transcript_index_body()

            _client.opensearch_client.indices.create(
                index=settings.OPENSEARCH_TRANSCRIPT_INDEX, body=transcript_index_config
            )

            logger.info(f"Created transcript index: {settings.OPENSEARCH_TRANSCRIPT_INDEX}")
        elif settings.OPENSEARCH_TRANSCRIPT_INDEX not in _tenant_mapping_checked:
            # Its own guard: a failed mapping check must not skip the speaker bootstrap.
            try:
                ensure_transcript_tenant_mapping(
                    _client.opensearch_client, settings.OPENSEARCH_TRANSCRIPT_INDEX
                )
                _tenant_mapping_checked.add(settings.OPENSEARCH_TRANSCRIPT_INDEX)
            except OpenSearchException as e:
                logger.exception(f"Could not verify the transcripts index tenant mapping: {e}")

        # Migrate concrete 'speakers' index to alias-based scheme (0.3.3 upgrade)
        migration_result = migrate_to_alias_based_indices()
        if migration_result.get("status") not in ("already_migrated", "skipped"):
            logger.info(f"Speaker index alias migration: {migration_result}")

        # The one speaker index. A fresh install gets only this; an upgraded install gets it
        # beside its legacy v3/v4 (read by the voiceprint upgrade, then deleted) and the alias
        # moves to it. Nothing here writes to a legacy index.
        ensure_speaker_index_v5()
        ensure_alias_on_v5()

        _restore_v3_from_backup(get_speaker_index_v3())

        # After every index above exists: a fresh index already has the field (no-op here).
        _ensure_availability_mappings(_client.opensearch_client)

    except OpenSearchUnavailableError as e:
        logger.error(f"Index bootstrap aborted — OpenSearch unavailable: {e}")
    except CLUSTER_UNAVAILABLE_ERRORS as e:
        # The previous handler was `except ConnectionError` — the *builtin*,
        # which opensearch-py's ConnectionError does not subclass, so every
        # cluster failure fell through to the generic handler below.
        logger.error(f"OpenSearch error creating indices: {e}")
    except ValueError as e:
        logger.error(f"Configuration error creating indices: {e}")
    except Exception:
        # Startup path: index bootstrap must never take the process down, so a
        # genuinely unexpected error is swallowed — but with a full traceback.
        logger.exception("Unexpected error creating indices")


def create_speaker_index_v4(index_name: str | None = None) -> bool:
    """
    Create a new speaker index with v4 dimensions (256-dim).
    Used for migration from v3 to v4.

    Args:
        index_name: Name for the new index (defaults to speakers_v4)

    Returns:
        True if successful
    """
    if not _client.opensearch_client:
        logger.warning("OpenSearch client not initialized")
        return False

    index_name = index_name or get_speaker_index_v4()

    try:
        # Check if index already exists
        if _client.opensearch_client.indices.exists(index=index_name):
            logger.info(f"V4 speaker index already exists: {index_name}")
            return True

        _client.opensearch_client.indices.create(
            index=index_name, body=speaker_index_body(PYANNOTE_EMBEDDING_DIMENSION_V4)
        )
        logger.info(f"Created v4 speaker index: {index_name}")
        return True

    except CLUSTER_UNAVAILABLE_ERRORS as e:
        logger.error(f"Error creating v4 speaker index: {e}")
        return False


# ---------------------------------------------------------------------------------------------
# speakers_v5: the one speaker index
# ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class V5State:
    """What :func:`ensure_speaker_index_v5` found or made."""

    index: str
    created: bool
    meta: dict[str, Any]


def speaker_index_meta(migrated_from: str | None) -> dict[str, Any]:
    """The ``_meta`` of a new ``speakers_v5``: which model wrote its vectors, and where from.

    ``embedding_model`` / ``model_revision`` / ``model_sha256`` come from the single
    :data:`embedding_models.SPEAKER_EMBEDDING_MODEL` pin. ``math`` and ``engine_version`` are the
    engine's (``Admin.Capacity``) and are filled in by :func:`update_speaker_index_meta` once the
    engine is reachable. ``migrated_from`` is the concrete index the alias pointed at just before
    this one existed (``None`` on a fresh install): the only record, once the alias has moved, of
    which legacy index the voiceprint upgrade must read.
    """
    pin = embedding_models.SPEAKER_EMBEDDING_MODEL
    return {
        "embedding_model": pin.embedding_model,
        "model_revision": pin.model_revision,
        "model_sha256": pin.model_sha256,
        "dim": SPEAKER_EMBEDDING_DIMENSION,
        "math": None,
        "engine_version": None,
        "created_at": datetime.datetime.now(datetime.UTC).isoformat(),
        "migrated_from": migrated_from,
    }


def _alias_bindings(client: Any, alias: str) -> list[str]:
    """Every concrete index ``alias`` points at (empty when it is not an alias)."""
    try:
        return sorted(client.indices.get_alias(name=alias))
    except NotFoundError:
        return []
    except CLUSTER_UNAVAILABLE_ERRORS as e:
        raise OpenSearchUnavailableError(f"Could not resolve alias '{alias}'") from e


def _read_meta(client: Any, index: str) -> dict[str, Any]:
    mapping = client.indices.get_mapping(index=index)
    first: dict[str, Any] = next(iter(mapping.values()), {})
    return dict(first.get("mappings", {}).get("_meta", {}))


def ensure_speaker_index_v5() -> V5State | None:
    """Create ``speakers_v5`` with its ``_meta`` if it is absent. Idempotent and race-safe.

    ``migrated_from`` is read from the alias just before the create. A replica that loses the race
    (``resource_already_exists_exception``) reads the winner's ``_meta`` back and carries on, so
    every process ends with the same index and the same record of the legacy source.

    Returns:
        The index state, or ``None`` when no client is configured.

    Raises:
        OpenSearchUnavailableError: The cluster could not answer.
    """
    client = _client.opensearch_client
    if not client:
        return None
    v5 = get_speaker_index_v5()
    if _safe_index_exists(v5):
        return V5State(v5, False, _read_meta(client, v5))
    bound = [name for name in _alias_bindings(client, get_speaker_index()) if name != v5]
    meta = speaker_index_meta(bound[0] if bound else None)
    try:
        client.indices.create(index=v5, body=speaker_index_body(SPEAKER_EMBEDDING_DIMENSION, meta))
    except RequestError as e:
        if e.error != "resource_already_exists_exception":
            raise
        return V5State(v5, False, _read_meta(client, v5))
    logger.info(
        f"Created speaker index {v5} (dim={SPEAKER_EMBEDDING_DIMENSION}, from {meta['migrated_from']})"
    )
    return V5State(v5, True, meta)


def ensure_alias_on_v5() -> Literal["unchanged", "moved", "blocked", "absent"]:
    """Make the ``speakers`` alias point at ``speakers_v5`` and nothing else, in ONE request.

    Every other binding of the alias is removed in the same ``_aliases`` call that adds v5
    (OpenSearch applies the actions as a single atomic transaction, so the alias never points at
    both or at neither; ``alias_swap`` builds the body). Idempotent.

    Returns:
        ``unchanged`` (already only v5), ``moved``, ``blocked`` (a CONCRETE index is named
        ``speakers``: the pre-alias layout, renamed by ``migrate_to_alias_based_indices``, never
        touched here) or ``absent`` (v5 does not exist yet).
    """
    client = _client.opensearch_client
    if not client:
        return "absent"
    v5, alias = get_speaker_index_v5(), get_speaker_index()
    if not _safe_index_exists(v5):
        return "absent"
    bound = _alias_bindings(client, alias)
    if bound == [v5]:
        return "unchanged"
    if not bound and _safe_index_exists(alias):
        logger.error(
            f"'{alias}' is a concrete index, not an alias; refusing to move it to {v5} "
            "(migrate_to_alias_based_indices renames it first)"
        )
        return "blocked"
    actions = [AliasAction.remove(name, alias) for name in bound if name != v5]
    if v5 not in bound:
        actions.append(AliasAction.add(v5, alias))
    try:
        apply_alias_actions(client, actions)
    except (NotFoundError, RequestError):
        # A replica moved the alias between the read and the request.
        if _alias_bindings(client, alias) == [v5]:
            return "unchanged"
        raise
    invalidate_active_speaker_index_cache()
    logger.info(f"Moved alias {alias}: {bound or 'none'} -> {v5}")
    return "moved"


def update_speaker_index_meta(updates: Mapping[str, Any]) -> dict[str, Any]:
    """Set keys of ``speakers_v5``'s ``_meta`` (the engine's ``math`` and ``engine_version``).

    ``PUT _mapping`` replaces the whole ``_meta`` object, so the current one is read, merged with
    ``updates`` and written back.

    Returns:
        The ``_meta`` now stored.
    """
    client = _client.opensearch_client
    if not client:
        return {}
    v5 = get_speaker_index_v5()
    merged = {**_read_meta(client, v5), **updates}
    client.indices.put_mapping(index=v5, body={"_meta": merged})
    return merged
