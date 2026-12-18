"""kNN health: error classification, the literal-vector probe and its TTL cache.

Registry state is not runtime truth (issue #540): :func:`probe_knn_health` asks the vector
plane itself. The client and the index primitives are read through the ``client`` module
(``client.opensearch_client``), so its lazy re-initialisation and a test's patch on either
reach this module.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass

from opensearchpy.exceptions import OpenSearchException

from app.services.opensearch_service import client
from app.services.opensearch_service.client import OpenSearchUnavailableError

logger = logging.getLogger(__name__)


#: OpenSearch's rejection when ``embedding`` is a ``knn_vector`` with no ANN
#: method. Lower-cased for substring matching. This is a MAPPING statement, not
#: a health one — see :func:`probe_knn_health`.
_ANN_UNSUPPORTED_MARKER = "not built for ann search"


#: OpenSearch error types that name a damaged shard or vector segment. Anything else, including
#: a closed index, a 503 or a missing document, is a different fault and never a repair trigger.
_CORRUPTION_ERROR_TYPES = frozenset(
    {"already_closed_exception", "no_shard_available_action_exception"}
)

#: Reason text of the wrong-mapping rejection (the type is a generic ``illegal_argument_exception``).
_WRONG_MAPPING_REASON = "not knn_vector type"


def _error_types_and_reasons(error: Exception) -> tuple[set[str], list[str]]:
    """Collect every ``type`` and ``reason`` in an OpenSearch error body.

    Walks ``error.type``, ``root_cause`` and the ``caused_by`` chain of ``TransportError.info``.
    """
    info = getattr(error, "info", None)
    node = info.get("error") if isinstance(info, dict) else None
    types: set[str] = set()
    reasons: list[str] = []
    # opensearch-py's _raise_error stores the body's error TYPE as ``.error`` when the body parsed.
    top = getattr(error, "error", None)
    if isinstance(top, str) and re.fullmatch(r"[a-z_]+_exception", top):
        types.add(top)
    pending = [node] if isinstance(node, dict) else []
    while pending:
        current = pending.pop()
        if current.get("type"):
            types.add(str(current["type"]))
        if current.get("reason"):
            reasons.append(str(current["reason"]).lower())
        pending.extend(
            child
            for child in (*current.get("root_cause", []), current.get("caused_by"))
            if isinstance(child, dict)
        )
    return types, reasons


def _is_index_corruption_error(error: Exception) -> bool:
    """Check if an exception reports a damaged shard or a wrong embedding mapping.

    Classified on the structured body (``error.info["error"]`` types and reasons), never on
    ``str(error)``: a substring match read a ``NotFoundError`` whose body held a document id as
    corruption, and read a transient ``index_closed_exception`` or bare 503 the same way, which
    sent request paths into close/open/forcemerge against the live index. A missing document, a
    closed index and an unreachable cluster are unavailability, not corruption.
    """
    if getattr(error, "status_code", None) == 404:
        return False
    types, reasons = _error_types_and_reasons(error)
    if types & _CORRUPTION_ERROR_TYPES:
        return True
    return any(_WRONG_MAPPING_REASON in reason for reason in reasons)


def _is_unhealthy_index_error(error: Exception) -> bool:
    """Check if a health probe's failure means the index needs the self-heal.

    Wider than :func:`_is_index_corruption_error` on purpose: the periodic probe is the one
    place a closed index or a 5xx on a vector query is acted on (it reopens, never guesses),
    and it is serialized behind a lock. Still decided on status and error type, never on
    ``str(error)``, and a 404 is never unhealthy.
    """
    status = getattr(error, "status_code", None)
    if status == 404:
        return False
    if _is_index_corruption_error(error):
        return True
    types, _ = _error_types_and_reasons(error)
    return (
        status == 503
        or "index_closed_exception" in types
        or (
            "search_phase_execution_exception" in types
            and isinstance(status, int)
            and status >= 500
        )
    )


@dataclass(frozen=True)
class KnnProbeResult:
    """Verdict of a single cheap kNN query against one index.

    Attributes:
        status: One of ``healthy``, ``empty``, ``absent``, ``unsupported``,
            ``unknown``, ``corrupt``.
        detail: Human-readable context, present for the non-healthy verdicts.
        latency_ms: Round-trip time of the probe query, when one was issued.
    """

    status: str
    detail: str | None = None
    latency_ms: float | None = None

    @property
    def is_serviceable(self) -> bool:
        """True when the vector plane answered, or has nothing to answer with.

        An **empty** index is serviceable: it has nothing to return, which is not
        a fault. ``unsupported`` counts too — the index is intact, it simply does
        not host an ANN graph, so an ANN probe says nothing about its health and
        must never be read as a fault.

        ``absent`` and ``unknown`` are deliberately excluded: neither is evidence
        that the vector plane works.
        """
        return self.status in ("healthy", "empty", "unsupported")

    @property
    def is_corrupt(self) -> bool:
        """True only for a positively identified corrupt vector plane.

        Repair is destructive, so it keys off this rather than off
        ``not is_serviceable`` — the latter would also fire for ``absent`` and
        ``unknown``, neither of which repair can help.
        """
        return self.status == "corrupt"


def probe_knn_health(index_name: str) -> KnnProbeResult:
    """Ask the vector plane of *index_name* a question only it can answer.

    Registry state is not runtime truth (issue #540): a deployment can report a
    configured neural pipeline, a deployed ML model and a healthy BM25 plane
    while **every** kNN query answers ``503 search_phase_execution_exception``
    because the HNSW segments are corrupt. Lucene's text segments are crash-safe;
    the vector files are the fragile part, so a ``match_all`` probe — what
    :func:`~app.services.opensearch_service.repair.check_and_repair_indices` used
    to rely on — cannot see this failure at all.

    The query is a **literal** vector, never a ``neural`` query. A neural query
    round-trips through ML Commons text embedding, so a failure would be
    ambiguous between "the embedding model is down" and "the vector segments are
    corrupt" — and those have opposite remedies.

    Args:
        index_name: Concrete index to probe. Not an alias: the mapping read
            underneath is keyed by concrete index name.

    Returns:
        A :class:`KnnProbeResult`. ``corrupt`` is returned **only** for a 5xx
        error :func:`_is_index_corruption_error` recognises; anything else is
        ``unsupported`` or ``unknown``. Repair deletes an index on ``corrupt``,
        so over-reporting it is far more damaging than under-reporting.
    """
    if not client.opensearch_client:
        return KnnProbeResult("unknown", detail="OpenSearch client not initialized")

    try:
        if not client._safe_index_exists(index_name):
            return KnnProbeResult("absent", detail=f"Index '{index_name}' does not exist")
        # Mapping reads are keyed by concrete index; the kNN query itself is
        # happy against an alias.
        dimension = client._get_index_embedding_dimension(
            client._resolve_concrete_index(index_name)
        )
        ann_capable = client._supports_ann_search(index_name)
    except OpenSearchUnavailableError as e:
        return KnnProbeResult("unknown", detail=str(e))

    if dimension is None:
        return KnnProbeResult(
            "unsupported", detail=f"Index '{index_name}' declares no knn_vector dimension"
        )
    if not ann_capable:
        return KnnProbeResult(
            "unsupported",
            detail=f"Index '{index_name}' has a knn_vector field with no ANN method",
        )

    # A unit vector along the first axis. Direction is irrelevant — the probe
    # asks whether the graph can be traversed at all, not what it returns.
    vector = [1.0] + [0.0] * (dimension - 1)
    body = {
        "size": 0,
        "_source": False,
        "query": {"knn": {"embedding": {"vector": vector, "k": 1}}},
    }

    started = time.monotonic()
    try:
        client.opensearch_client.search(index=index_name, body=body)
    except OpenSearchException as e:  # classified below; see the docstring
        # "This field cannot serve an ANN query" is a statement about the
        # MAPPING, not the segments — the index is intact. It must be checked
        # first and matched NARROWLY: the rejection is a 400 carrying the
        # literal string `search_phase_execution_exception`, so
        # `_is_index_corruption_error` matches it and would report a healthy
        # index as corrupt.
        #
        # Deliberately not a blanket "any 4xx is fine": `index_closed_exception`
        # is also a 400 and is a real fault, so treating the whole class as
        # benign would report a closed index as serviceable.
        if _ANN_UNSUPPORTED_MARKER in str(e).lower():
            return KnnProbeResult("unsupported", detail=str(e))
        if _is_unhealthy_index_error(e):
            return KnnProbeResult("corrupt", detail=str(e))
        logger.warning(f"kNN probe of '{index_name}' was inconclusive: {e}", exc_info=True)
        return KnnProbeResult("unknown", detail=str(e))
    latency_ms = (time.monotonic() - started) * 1000.0

    # A kNN query against an empty index succeeds exactly like one against a
    # populated index, so the hit count cannot tell them apart — only a doc
    # count can. Getting this wrong reports a freshly rebuilt index as corrupt
    # and rebuilds it again, forever.
    try:
        count = int(client.opensearch_client.count(index=index_name).get("count", 0))
    except OpenSearchException as e:  # the probe itself already succeeded
        logger.warning(
            f"kNN probe of '{index_name}' could not read a doc count: {e}", exc_info=True
        )
        return KnnProbeResult("healthy", latency_ms=latency_ms)

    if count == 0:
        return KnnProbeResult(
            "empty",
            detail="Index exists and is queryable but holds no documents",
            latency_ms=latency_ms,
        )
    return KnnProbeResult("healthy", latency_ms=latency_ms)


#: ``index name -> (monotonic timestamp, verdict)``. Deliberately a wall-clock
#: TTL rather than the verify-once-and-trust-forever module flag used by
#: ``pipelines.is_neural_pipeline_available`` — a sticky boolean is the
#: same "registry state assumed to be runtime truth" shape as issue #540 itself.
_knn_health_cache: dict[str, tuple[float, KnnProbeResult]] = {}

KNN_HEALTH_CACHE_TTL_SECONDS = 15.0


def probe_knn_health_cached(
    index_name: str, ttl: float = KNN_HEALTH_CACHE_TTL_SECONDS
) -> KnnProbeResult:
    """TTL-cached :func:`probe_knn_health`, for surfaces that get polled.

    Args:
        index_name: Concrete index to probe.
        ttl: Seconds a verdict stays fresh. Short by design: a status page left
            open must reflect reality within seconds, not until the next restart.

    Returns:
        The cached verdict when fresh, otherwise a newly measured one.
    """
    now = time.monotonic()
    cached = _knn_health_cache.get(index_name)
    if cached is not None and now - cached[0] < ttl:
        return cached[1]
    result = probe_knn_health(index_name)
    _knn_health_cache[index_name] = (now, result)
    return result


def reset_knn_health_cache() -> None:
    """Drop every cached kNN verdict.

    Called after a repair so the next read measures the rebuilt index instead of
    replaying the verdict that triggered the repair.
    """
    _knn_health_cache.clear()
