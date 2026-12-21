"""Chunks-index lifecycle.

Create (versioned, behind both aliases), additive mapping steps, version check and the
``speaker_id`` coverage survey. Replacing an index is a rebuild and an alias swap
(``chunk_rebuild.py``), never a delete.
"""

import logging
from typing import Any

from opensearchpy.exceptions import OpenSearchException
from opensearchpy.exceptions import RequestError

from app.core.config import settings
from app.services.embeddings.space import SpaceIdentity
from app.services.embeddings.types import PROVIDER_OPENSEARCH
from app.services.embeddings.types import EmbeddingSpec
from app.services.ingest_artifacts import index_mapping as digest_mapping
from app.services.opensearch_service import client as _client
from app.services.opensearch_service.alias_swap import apply_alias_actions
from app.services.opensearch_service.client import OpenSearchUnavailableError

from . import chunk_index_topology as topology
from .derived_fields import ensure_derived_fields_pipeline
from .index_schema import _INDEX_VERSION
from .index_schema import ADDITIVE_MAPPING_STEPS

# Re-exported: test fixtures build their throwaway indices through index_admin.
from .index_schema import _get_index_body_with_dimension as _get_index_body_with_dimension
from .index_schema import build_versioned_index_body
from .index_tuning import apply_index_tuning
from .synonym_analysis import is_synonym_build_failure
from .synonym_analysis import without_synonym_analyzer
from .synonyms import ensure_synonym_file

logger = logging.getLogger(__name__)


def ensure_chunks_index_exists() -> bool:
    """Ensure the chunk plane exists: a versioned index behind both aliases.

    An existing plane (legacy concrete index or versioned) gets its version check and pending
    additive steps on EVERY index behind the write alias, so a building or retained index never
    lacks a field the live one has. A fresh install creates ``transcript_chunks_v6_0001`` and
    points both aliases at it in one atomic ``_aliases`` call.

    Returns:
        True if the plane exists or was created, False on error.
    """
    client = _client.opensearch_client
    if not client:
        logger.warning("OpenSearch client not initialized")
        return False

    try:
        # Every index of the plane names this pipeline as its final pipeline once it was
        # built from the current body; a missing one rejects every write to it.
        ensure_derived_fields_pipeline()
        current = topology.describe(client)
        if current.exists:
            _join_all_alias(client, current)
            # Every vector space's live index is brought up to date, not only the original
            # family's: an additive mapping step (SQ-M) must reach a named space too.
            for index in indices_to_maintain(client, current.rewrite_indices):
                # MAJOR version: log-only; a real upgrade is a rebuild (chunk_rebuild.py).
                _check_index_version(index)
                # MINOR (additive) steps: idempotent and non-destructive.
                _apply_pending_additive_steps(index)
                # Index-level speed arms (#1076 SQ-P); a no-op unless a knob is set.
                apply_index_tuning(client, index)
            return True

        index = topology.next_index_name(topology.list_versioned_indices(client))
        try:
            create_versioned_index(index, current_target_spec())
        except RequestError as e:
            if "resource_already_exists" not in str(e):
                raise
            # Another worker created it first; its alias call follows.
            logger.info(f"Chunk index {index} was created concurrently")
            return True
        apply_alias_actions(client, topology.create_actions(index))
        logger.info(
            f"Created chunk index {index} (version={_INDEX_VERSION}) behind "
            f"{topology.write_alias()} and {topology.read_alias()}"
        )
        return True
    except OpenSearchException as e:
        logger.exception(f"Error creating chunks index: {e}")
        return False


def _join_all_alias(client: Any, current: topology.ChunkTopology) -> None:
    """Planes made before #978 are not in the all alias yet (idempotent add)."""
    apply_alias_actions(client, topology.all_alias_actions(current.rewrite_indices))


def ensure_all_alias(client: Any | None = None) -> bool:
    """Put an existing chunk plane into :func:`~.chunk_index_topology.all_alias`, nothing else.

    A 0.6.x index (the concrete ``transcript_chunks``) joins the alias as it is: one topology
    read and one idempotent ``_aliases`` call, no index created and no document copied. For a
    caller that only needs to READ through the all alias, such as the maintenance pass, which
    must not create an index from a worker that lacks the synonym mount.

    Args:
        client: The OpenSearch client; the shared one when None.

    Returns:
        Whether a chunk plane exists (False: there is nothing to alias, and nothing is indexed).

    Raises:
        OpenSearchException: The cluster could not answer.
    """
    client = client or _client.opensearch_client
    current = topology.describe(client)
    if current.exists:
        _join_all_alias(client, current)
    return current.exists


def current_target_spec() -> EmbeddingSpec:
    """The spec the configured provider and model produce now (what a fresh index holds)."""
    from app.services.embeddings.factory import active_catalog_model
    from app.services.embeddings.factory import spec_for

    return spec_for(active_catalog_model(), settings.SEARCH_EMBEDDING_PROVIDER)


def create_versioned_index(
    index: str,
    spec: EmbeddingSpec,
    *,
    ml_model_id: str | None = None,
    ingest_pipeline: str | None = None,
    building: bool = False,
    identity: SpaceIdentity | None = None,
) -> None:
    """Create one versioned chunk index, in no alias yet.

    ``building`` creates it for a bulk rebuild: ``refresh_interval -1`` and no replicas, the
    settings OpenSearch recommends for a bulk load
    (https://docs.opensearch.org/latest/tuning-your-cluster/performance/), restored by
    :func:`finish_building_index` before the swap.

    Raises:
        OpenSearchException: the create failed.
    """
    import datetime

    if spec.provider == PROVIDER_OPENSEARCH and ingest_pipeline is None:
        ingest_pipeline = settings.OPENSEARCH_NEURAL_PIPELINE
    ensure_derived_fields_pipeline()
    # The synonym filter's file must exist before the index that names it is created.
    ensure_synonym_file()
    body = build_versioned_index_body(
        spec,
        created_at=datetime.datetime.now(datetime.UTC).isoformat(),
        ml_model_id=ml_model_id,
        ingest_pipeline=ingest_pipeline,
        identity=identity,
    )
    if building:
        body["settings"]["index"]["refresh_interval"] = "-1"
        body["settings"]["index"]["number_of_replicas"] = 0
    client = _client.opensearch_client
    if client is None:
        raise OpenSearchUnavailableError("OpenSearch client unavailable")
    try:
        client.indices.create(index=index, body=body)
    except RequestError as exc:
        if not is_synonym_build_failure(exc):
            raise
        # The rule file is absent on the node (synonym_analysis.py): index without synonyms.
        logger.warning(
            "Creating %s without the synonym analyzer: OpenSearch cannot read its rule file "
            "(%s). Synonyms stay unavailable on this index until its copy rebuild.",
            index,
            exc,
        )
        client.indices.create(index=index, body=without_synonym_analyzer(body))


def finish_building_index(index: str) -> None:
    """Restore the steady-state settings of a built index and make its documents visible."""
    client = _client.opensearch_client
    if client is None:
        raise OpenSearchUnavailableError("OpenSearch client unavailable")
    client.indices.put_settings(
        index=index,
        body={
            "index": {
                "refresh_interval": "1s",
                "number_of_replicas": settings.OPENSEARCH_CHUNKS_INDEX_REPLICAS,
            }
        },
    )
    client.indices.refresh(index=index)


def indices_to_maintain(client: Any, original_indices: tuple[str, ...]) -> list[str]:
    """The original family's indices plus every named space's live index, each once."""
    return list(dict.fromkeys([*original_indices, *topology.live_indices(client)]))


def _check_index_version(index_name: str) -> None:
    """Check the index version stored in _meta and log a warning if outdated.

    Args:
        index_name: Name of the index to check.
    """
    if not _client.opensearch_client:
        return

    try:
        mapping = _client.opensearch_client.indices.get_mapping(index=index_name)
        meta = mapping.get(index_name, {}).get("mappings", {}).get("_meta", {})
        stored_version = meta.get("version", 0)

        if stored_version < _INDEX_VERSION:
            logger.warning(
                f"Index '{index_name}' is version {stored_version}, "
                f"latest is {_INDEX_VERSION}. "
                f"Run a full reindex to pick up mapping and analyzer changes."
            )
        elif stored_version == _INDEX_VERSION:
            logger.debug(f"Index '{index_name}' is at current version {_INDEX_VERSION}")
    except OpenSearchException as e:
        logger.warning(f"Could not check index version for {index_name}: {e}", exc_info=True)


def _apply_pending_additive_steps(index_name: str) -> None:
    """Bring an EXISTING index's additive (MINOR) schema up to date, in place.

    This is the machinery that makes "add a field" not cost a reindex.
    ``_check_index_version`` above only *logs* a MAJOR-version drift — nothing
    upgrades a live index's analyzer or vector dimension without a rebuild into
    a new versioned index and an alias swap (``chunk_rebuild.py``). An additive field is a
    different kind of change: no existing document has an opinion about a field
    it has never seen, so OpenSearch's ``indices.put_mapping`` can add one to a
    live index with no downtime, no delete, and no reindex.

    **Idempotent by construction, twice over.** The version comparison below
    skips work once ``additive_version`` already meets the target, so a second
    call in the same process is a single ``get_mapping`` and nothing else. And
    even without that gate, PUTting an unchanged field definition is itself a
    no-op to OpenSearch's mapping-merge — so calling this against an index that
    somehow already has the fields (say, from a hand-run ``put_mapping``) is
    still safe; only a field whose type genuinely CHANGED would error, and that
    is precisely a case this mechanism is not for (bump ``_INDEX_VERSION``
    instead).

    **Stops before a ``needs_rebuild`` step** (new analyzers): it cannot be applied to an open
    index, and a later in-place step is not applied past it, so the stamp never skips a step.

    **Deliberately never starts a rebuild.** Nothing an additive step needs to do
    requires a second index, and reaching for one here would turn a live,
    zero-downtime field addition into a full re-embed. See
    ``tests/unit/search/test_index_additive_version.py`` for the structural guard.

    Args:
        index_name: The chunks index to check and, if needed, update.
    """
    if not _client.opensearch_client:
        return

    try:
        mapping = _client.opensearch_client.indices.get_mapping(index=index_name)
        meta = mapping.get(index_name, {}).get("mappings", {}).get("_meta", {}) or {}
        current_additive = int(meta.get("additive_version", 0) or 0)

        pending = []
        for step in ADDITIVE_MAPPING_STEPS:
            if step.version <= current_additive:
                continue
            if step.needs_rebuild:
                # New analysis cannot be added to an open index: only a copy-mode rebuild
                # (copy_rebuild.py) brings the index to this step, and the stamp stays below it
                # until then, which is what ``index_health.backfill_pending`` reads.
                logger.info(
                    f"Index '{index_name}' needs a copy-mode rebuild for additive step "
                    f"{step.version}: {step.description}"
                )
                break
            pending.append(step)
        if not pending:
            logger.debug(
                f"Index '{index_name}' additive schema is current "
                f"(additive_version={current_additive})"
            )
            return

        for step in pending:
            _client.opensearch_client.indices.put_mapping(
                index=index_name, body={"properties": step.properties}
            )
            logger.info(
                f"Applied additive mapping step {step.version} to '{index_name}': "
                f"{step.description}"
            )

        # Preserve whatever MAJOR version is already stored — this call must
        # never claim the index reached a major version it did not actually
        # reindex to. Only additive_version moves.
        new_additive_version = max(step.version for step in pending)
        _client.opensearch_client.indices.put_mapping(
            index=index_name,
            # Every other _meta key is sent back unchanged: a versioned index's
            # ``embedding`` spec lives here too, and the docs do not promise a merge.
            body={
                "_meta": {
                    **meta,
                    "version": meta.get("version", 0),
                    "additive_version": new_additive_version,
                }
            },
        )
        logger.info(f"Index '{index_name}' additive_version now {new_additive_version}")
    except OpenSearchException as e:
        # Soft on purpose: steps are idempotent and are retried on the next startup.
        logger.exception(f"Could not apply pending additive mapping steps to '{index_name}': {e}")


def survey_speaker_id_coverage() -> dict[str, Any]:
    """Measure what fraction of the CHUNK plane carries the new ``speaker_id`` field.

    This is the instrument a future "flip the speaker filter from names to ids"
    decision would read before proposing it (services/search/CLAUDE.md's rule for a
    measured change, same shape as ``embedding_provenance.survey_embedding_models``).
    It does **not** decide anything itself — ``speaker_id``/``profile_id`` are written
    going forward and backfilled lazily (rename propagation, per-file reindex, the
    opt-in maintenance pass), so coverage starts near 0% on any existing deployment
    and climbs only as documents are naturally rewritten.

    **Deliberately not built on the ``_get_indexed_uuids`` shape.** That function's
    ``terms`` aggregation on ``file_uuid`` has a hard 50,000-bucket ceiling — past
    that many distinct files it silently truncates and undercounts. This survey
    never enumerates distinct values at all: a ``filter`` aggregation returns one
    bounded ``doc_count``, correct at any corpus size.

    Returns:
        ``{"verdict": ..., "total": int, "with_speaker_id": int, "coverage_ratio": float}``.
        ``verdict`` is ``"unavailable"`` (no client, no index, or the query failed —
        never read as "zero coverage"), ``"empty"`` (index exists, chunk plane has
        no documents), or ``"measured"``.
    """
    empty_result: dict[str, Any] = {
        "verdict": "unavailable",
        "total": 0,
        "with_speaker_id": 0,
        "coverage_ratio": 0.0,
    }
    if not _client.opensearch_client:
        return empty_result

    index_name = topology.read_alias()
    try:
        if not _client.opensearch_client.indices.exists(index=index_name):
            return empty_result

        response = _client.opensearch_client.search(
            index=index_name,
            body={
                "size": 0,
                "track_total_hits": True,
                "query": {"bool": {"filter": [digest_mapping.chunk_plane_clause()]}},
                "aggs": {"with_speaker_id": {"filter": {"exists": {"field": "speaker_id"}}}},
            },
        )
    except OpenSearchException as e:
        logger.warning(f"Could not survey speaker_id coverage: {e}", exc_info=True)
        return empty_result

    total = int((response.get("hits") or {}).get("total", {}).get("value", 0) or 0)
    if total == 0:
        return {"verdict": "empty", "total": 0, "with_speaker_id": 0, "coverage_ratio": 0.0}

    with_speaker_id = int(
        (response.get("aggregations") or {}).get("with_speaker_id", {}).get("doc_count", 0) or 0
    )
    return {
        "verdict": "measured",
        "total": total,
        "with_speaker_id": with_speaker_id,
        "coverage_ratio": round(with_speaker_id / total, 4),
    }
