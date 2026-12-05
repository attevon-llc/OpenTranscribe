"""Which optional BM25 fields a search adds to the always-searched ones (#1076 SQ-L).

Two things widen the field list beyond ``content``, ``content.exact``, ``title`` and
``speaker``: ``content_<lang>`` for the languages the caller's visible corpus actually holds,
and ``content.syn`` when the admin has turned synonyms on and saved at least one rule.

The language set comes from one ``terms`` aggregation on ``language`` under the SAME filters
the search applies (tenant, access, availability, the request's own filters), so a caller never
queries a language field for documents they cannot see. It is cached per
(filters, corpus version) in this process. The invalidation signal is
``chat.retrieval_cache.corpus_version``, which every chunk-indexing write bumps (the caching
rule in ``app/core/CLAUDE.md``); the TTL is only the backstop for the Redis outage in which that
version cannot be read. A stale answer can only be a superset or a just-missing language: it
never changes which documents are visible, because the filters are applied by the query itself.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from dataclasses import dataclass
from typing import Any

from cachetools import TTLCache
from opensearchpy.exceptions import OpenSearchException

from app.db.session_utils import session_scope
from app.services.ingest_artifacts.index_mapping import chunk_plane_clause
from app.services.search.language_fields import SEARCH_LANGUAGE_FIELDS
from app.services.search.space_routing import SpaceHandle
from app.services.search.synonym_analysis import synonyms_supported
from app.services.search.synonyms import load_state

logger = logging.getLogger(__name__)

_CACHE_TTL_SECONDS = 300
_CACHE_MAX_ENTRIES = 256
_lock = threading.Lock()
_cache: TTLCache[tuple[str, str, str], tuple[str, ...]] = TTLCache(
    maxsize=_CACHE_MAX_ENTRIES, ttl=_CACHE_TTL_SECONDS
)


@dataclass(frozen=True)
class FieldOptions:
    """Optional fields for one search. The default adds nothing (the pre-SQ-L field list)."""

    languages: tuple[str, ...] = ()
    synonyms: bool = False


def synonyms_active() -> bool:
    """Whether a search should add ``content.syn``: supported, on, and at least one rule."""
    if not synonyms_supported():
        return False
    with session_scope() as db:
        return load_state(db).active


def _language_filter_values(filters: list[dict[str, Any]]) -> list[str]:
    """The languages named by ``term: {language: ...}`` filters (``lang:`` or the parameter)."""
    return [
        str(clause["term"]["language"])
        for clause in filters
        if isinstance(clause.get("term"), dict) and "language" in clause["term"]
    ]


def _corpus_version() -> str:
    # Imported here: chat.retrieval_cache imports the search package at module level.
    from app.services.chat.retrieval_cache import corpus_version

    return corpus_version()


def _languages_in_corpus(
    client: Any, filters: list[dict[str, Any]], space: SpaceHandle
) -> tuple[str, ...]:
    digest = hashlib.sha256(json.dumps(filters, sort_keys=True, default=str).encode()).hexdigest()
    key = (digest, _corpus_version(), space.read_alias)
    with _lock:
        cached = _cache.get(key)
    if cached is not None:
        return cached
    try:
        response = client.search(
            index=space.read_alias,
            body={
                "size": 0,
                "query": {"bool": {"filter": [*filters, chunk_plane_clause()]}},
                "aggs": {
                    "languages": {
                        "terms": {
                            "field": "language",
                            "include": list(SEARCH_LANGUAGE_FIELDS),
                            "size": len(SEARCH_LANGUAGE_FIELDS),
                        }
                    }
                },
            },
        )
    except OpenSearchException:
        # Language fields only add recall; the search itself reports a real outage.
        logger.warning("Could not read the corpus languages; searching content only", exc_info=True)
        return ()
    buckets = response["aggregations"]["languages"]["buckets"]
    found = tuple(sorted(str(bucket["key"]) for bucket in buckets))
    with _lock:
        _cache[key] = found
    return found


def resolve_field_options(
    client: Any, filters: list[dict[str, Any]], space: SpaceHandle
) -> FieldOptions:
    """The optional fields for a search under ``filters``.

    A ``language`` filter makes the answer that language alone (when it has a field), with no
    aggregation: documents of any other language are filtered out anyway. Otherwise the corpus
    languages are read from ``space``'s alias, the family the search itself reads.
    """
    synonyms = synonyms_active()
    if client is None:
        return FieldOptions(synonyms=synonyms)
    wanted = _language_filter_values(filters)
    if wanted:
        languages = tuple(sorted(set(wanted) & set(SEARCH_LANGUAGE_FIELDS)))
    else:
        languages = _languages_in_corpus(client, filters, space)
    return FieldOptions(languages=languages, synonyms=synonyms)
