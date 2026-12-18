"""OpenSearch client construction and low-level index primitives.

Owns the process-wide ``opensearch_client`` singleton. Every other module in
this package reads it through this module (``client.opensearch_client``) so the
lazy re-initialisation performed by :func:`get_opensearch_client` is visible
everywhere.

The index-introspection helpers below deliberately separate **"the thing is
absent"** from **"the cluster could not answer"**. Collapsing the two (the
previous ``except Exception: return False``) made a misconfigured or
unreachable cluster indistinguishable from an empty one — and callers use
these answers to decide whether to create, alias, or *delete* an index.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

from opensearchpy import OpenSearch
from opensearchpy import RequestsHttpConnection
from opensearchpy.exceptions import ConnectionError as OpenSearchConnectionError
from opensearchpy.exceptions import ConnectionTimeout as OpenSearchConnectionTimeout
from opensearchpy.exceptions import ImproperlyConfigured
from opensearchpy.exceptions import NotFoundError
from opensearchpy.exceptions import SerializationError
from opensearchpy.exceptions import TransportError

from app.core.config import settings
from app.core.exceptions import SearchIndexError
from app.core.opensearch_auth import opensearch_connection_kwargs

logger = logging.getLogger(__name__)


class OpenSearchUnavailableError(SearchIndexError, RuntimeError):
    """The cluster could not answer a request (connection/auth/transport).

    Raised by the index-introspection helpers instead of returning a
    "not present" answer, so a broken cluster can never be mistaken for an
    empty one by index bootstrap, alias migration, or index deletion logic.

    A :class:`SearchIndexError`, so an outage that reaches a route is answered 503 by the
    application error handler (``main.handle_app_error``), which returns ``exc.message``. Raise
    sites therefore never interpolate the caught exception into the message (it can quote the
    cluster's own error body); the cause stays on ``__cause__`` for the log.
    """


# Errors that mean "the cluster could not answer", as opposed to NotFoundError
# which means "the cluster answered: that index/alias does not exist".
# NotFoundError also subclasses TransportError, so it must be caught FIRST.
CLUSTER_UNAVAILABLE_ERRORS = (
    OpenSearchConnectionError,  # includes ConnectionTimeout and SSLError
    TransportError,  # includes Authentication/Authorization/Request/Conflict
    SerializationError,
    ImproperlyConfigured,
    OSError,  # builtin socket/DNS failures raised below opensearch-py
)

# What a caller of the client or of a service helper can catch: the cluster could not answer, or
# the helper said so.
OPENSEARCH_CALL_ERRORS = (*CLUSTER_UNAVAILABLE_ERRORS, OpenSearchUnavailableError)


# Initialize the OpenSearch client (skipped when OPENSEARCH_ENABLED=false)
opensearch_client: OpenSearch | None
if not settings.OPENSEARCH_ENABLED:
    logger.info("OpenSearch is disabled (OPENSEARCH_ENABLED=false), skipping client initialization")
    opensearch_client = None
else:
    try:
        opensearch_client = OpenSearch(
            **opensearch_connection_kwargs(connection_class=RequestsHttpConnection)
        )
        logger.info("OpenSearch client initialized successfully")
    except (ImproperlyConfigured, OpenSearchConnectionError, ValueError, OSError) as e:
        logger.error(f"Configuration error initializing OpenSearch client: {e}")
        opensearch_client = None
    except Exception:
        # Construction is pure config parsing; anything else is unexpected, but
        # a bad OpenSearch config must not prevent the process from booting.
        logger.exception("Unexpected error initializing OpenSearch client")
        opensearch_client = None


def get_opensearch_client() -> OpenSearch | None:
    """Get the OpenSearch client, attempting lazy initialization if None.

    If the client was not initialized at module load time (e.g., OpenSearch
    was not yet available), this function attempts to create a new client.

    Returns:
        OpenSearch client instance, or None if connection fails.
    """
    global opensearch_client
    if opensearch_client is not None:
        return opensearch_client

    try:
        opensearch_client = OpenSearch(
            **opensearch_connection_kwargs(connection_class=RequestsHttpConnection)
        )
        logger.info("OpenSearch client lazily initialized successfully")
        return opensearch_client
    except (ImproperlyConfigured, OpenSearchConnectionError, ValueError, OSError) as e:
        logger.warning(f"Lazy OpenSearch client initialization failed: {e}")
        return None


# Differs from indexing.bulk.BulkIndexMixin._retry_failed_docs: re-sends the SAME call after a read timeout only;
# it never inspects per-item bulk errors.
def call_idempotent_write(write: Callable[..., Any], /, **kwargs: Any) -> Any:
    """Call an indexing write with the indexing timeout, retrying read timeouts (#1182).

    ``write`` is a bound client method such as ``client.bulk`` or ``client.index``. The
    per-call ``request_timeout`` is ``OPENSEARCH_INDEX_TIMEOUT_S`` (bulk writes need far more
    than the client's 10 s default under load) and is applied to this call only, so search and
    other query timeouts are untouched.

    Only ``ConnectionTimeout`` is retried, up to ``OPENSEARCH_INDEX_TIMEOUT_RETRIES`` more
    times. That is safe ONLY for writes that carry an explicit document ``_id``: the first
    request may have been applied even though the response never arrived, and re-sending it
    then overwrites rather than duplicates. Do not use this for auto-id writes. A client-wide
    ``retry_on_timeout`` is deliberately not used, since it would also re-run searches.
    """
    kwargs.setdefault("request_timeout", settings.OPENSEARCH_INDEX_TIMEOUT_S)
    retries = max(0, int(settings.OPENSEARCH_INDEX_TIMEOUT_RETRIES))
    for attempt in range(retries + 1):
        try:
            return write(**kwargs)
        except OpenSearchConnectionTimeout:
            if attempt >= retries:
                raise
            logger.warning(
                "OpenSearch write timed out after %ss (attempt %d/%d); retrying",
                kwargs["request_timeout"],
                attempt + 1,
                retries + 1,
            )
            time.sleep(min(2.0 * (attempt + 1), 10.0))
    return None


def _is_alias(name: str) -> bool:
    """Report whether ``name`` resolves to an alias rather than a concrete index.

    Args:
        name: Alias or index name to test.

    Returns:
        True if ``name`` is an alias; False if the cluster answered that it is
        not (absent, or a concrete index).

    Raises:
        OpenSearchUnavailableError: The cluster could not answer.
    """
    if not opensearch_client:
        return False
    try:
        return bool(opensearch_client.indices.exists_alias(name=name))
    except NotFoundError:
        return False
    except CLUSTER_UNAVAILABLE_ERRORS as e:
        raise OpenSearchUnavailableError(f"Could not check alias '{name}'") from e


def _get_alias_target(alias_name: str) -> str | None:
    """Resolve the concrete index an alias points to.

    Args:
        alias_name: Alias to resolve.

    Returns:
        The concrete index name, or None if ``alias_name`` is not an alias.

    Raises:
        OpenSearchUnavailableError: The cluster could not answer.
    """
    if not opensearch_client:
        return None
    try:
        result = opensearch_client.indices.get_alias(name=alias_name)
        # The result maps each concrete index name to its aliases dict, keyed by alias name.
        indices = list(result.keys())
        return indices[0] if indices else None
    except NotFoundError:
        return None
    except CLUSTER_UNAVAILABLE_ERRORS as e:
        raise OpenSearchUnavailableError(f"Could not resolve alias '{alias_name}'") from e


def _safe_index_exists(index_name: str) -> bool:
    """Report whether a concrete index exists.

    Args:
        index_name: Index to test.

    Returns:
        True if the index exists, False if the cluster answered that it does not.

    Raises:
        OpenSearchUnavailableError: The cluster could not answer. Callers must
            not treat this as "absent" — see the module docstring.
    """
    if not opensearch_client:
        return False
    try:
        return bool(opensearch_client.indices.exists(index=index_name))
    except NotFoundError:
        return False
    except CLUSTER_UNAVAILABLE_ERRORS as e:
        raise OpenSearchUnavailableError(f"Could not check index '{index_name}'") from e


def _get_index_embedding_dimension(index_name: str) -> int | None:
    """Read the ``embedding`` knn_vector dimension from an index mapping.

    Args:
        index_name: Index whose mapping to read.

    Returns:
        The declared dimension, or None when the index has no ``embedding``
        field, no declared dimension, or does not exist.

    Raises:
        OpenSearchUnavailableError: The cluster could not answer.
    """
    if not opensearch_client:
        return None
    try:
        mapping = opensearch_client.indices.get_mapping(index=index_name)
    except NotFoundError:
        return None
    except CLUSTER_UNAVAILABLE_ERRORS as e:
        raise OpenSearchUnavailableError(f"Could not read mapping for '{index_name}'") from e

    props = mapping.get(index_name, {}).get("mappings", {}).get("properties", {})
    dim = props.get("embedding", {}).get("dimension")
    if dim is None:
        return None
    try:
        return int(dim)
    except (TypeError, ValueError):
        logger.warning(f"Index '{index_name}' declares a non-numeric embedding dimension: {dim!r}")
        return None


def query_embedding_dimension_mismatch(index_name: str, query_embedding: list[float]) -> bool:
    """Detect a kNN read whose query vector dimension disagrees with the index.

    Mirrors the write-side dimension guards in ``speaker_write.py`` (which
    refuse to *index* a mismatched vector) on the read side, which previously
    had no guard at all: a mismatched kNN query is simply caught by
    OpenSearch and returns an empty hit list, indistinguishable from "no
    match found" (issue #657, defect 2).

    Args:
        index_name: The concrete index (or alias) about to be queried.
        query_embedding: The vector about to be sent as the kNN query.

    Returns:
        True when the index's declared dimension is known and disagrees with
        ``len(query_embedding)``. False when they agree OR the dimension
        could not be determined (fail-open on *detection* only — the guard
        is a visibility improvement, not a new way to refuse a legitimate
        query when the index is simply unreachable for the mapping check).
    """
    if not query_embedding:
        return False
    try:
        concrete = _resolve_concrete_index(index_name)
        dimension = _get_index_embedding_dimension(concrete)
    except OpenSearchUnavailableError:
        return False
    if dimension is None:
        return False
    if len(query_embedding) != dimension:
        logger.error(
            "EMBEDDING_DIMENSION_MISMATCH: query vector has %d dims but index "
            "'%s' (resolved from '%s') declares %d. This kNN read will silently "
            "return zero hits — almost certainly a v3/v4 migration in progress "
            "(issue #657).",
            len(query_embedding),
            concrete,
            index_name,
            dimension,
        )
        return True
    return False


def _resolve_concrete_index(name: str) -> str:
    """Resolve *name* to the concrete index a mapping response is keyed by.

    ``indices.get_mapping(index=<alias>)`` answers with the **concrete** index
    as the top-level key, so any code doing ``mapping.get(name)`` silently reads
    ``{}`` when handed an alias — and this deployment reaches the speaker plane
    through the ``speakers`` alias.

    Args:
        name: An alias or a concrete index name.

    Returns:
        The concrete index behind an alias, or *name* unchanged when it is
        already concrete or cannot be resolved.
    """
    try:
        if _is_alias(name):
            return _get_alias_target(name) or name
    except OpenSearchUnavailableError:
        return name
    return name


def _supports_ann_search(index_name: str) -> bool:
    """Report whether ``embedding`` on *index_name* can serve an ANN ``knn`` query.

    A ``knn_vector`` field is **not** automatically ANN-searchable. Declared
    without a ``method`` block it has no HNSW graph, supports only exact
    script-score scoring, and rejects an ANN ``knn`` query with
    ``400 … Field 'embedding' is not built for ANN search``. The legacy
    ``transcripts`` index in this deployment is exactly that shape.

    This distinction is load-bearing: that 400 carries the string
    ``search_phase_execution_exception``, which
    :func:`_is_index_corruption_error` matches — so without this check a
    perfectly intact index reads as corrupt and the health check rebuilds it on
    every tick.

    Args:
        index_name: Index whose mapping to read.

    Returns:
        True when ``embedding`` declares a kNN ``method`` (i.e. an ANN index).

    Raises:
        OpenSearchUnavailableError: The cluster could not answer.
    """
    if not opensearch_client:
        return False
    concrete = _resolve_concrete_index(index_name)
    try:
        mapping = opensearch_client.indices.get_mapping(index=concrete)
    except NotFoundError:
        return False
    except CLUSTER_UNAVAILABLE_ERRORS as e:
        raise OpenSearchUnavailableError(f"Could not read mapping for '{concrete}'") from e

    embedding = (
        mapping.get(concrete, {}).get("mappings", {}).get("properties", {}).get("embedding", {})
    )
    return embedding.get("type") == "knn_vector" and bool(embedding.get("method"))
