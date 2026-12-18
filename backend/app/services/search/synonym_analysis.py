"""The analysis settings and mapping that give ``content.syn`` a synonym search analyzer (#1076 SQ-L).

OpenSearch's Refresh Search Analyzer API reloads a token filter's resource file on a live
index, but only for a filter with ``updateable: true``, and such a filter is legal only in a
SEARCH analyzer because existing documents are not re-analysed
(https://docs.opensearch.org/latest/im-plugin/refresh-analyzer/). So a synonym edit is one
file write and one ``_refresh_search_analyzers`` call: no reindex, no index close.

The file is read from the node's ``config`` directory (``synonyms_path`` is relative to it).
``docker-compose.yml`` mounts the ``opensearch-synonyms`` model-cache directory there as
``config/analysis`` so the backend can write it. A managed domain (``OPENSEARCH_AUTH=sigv4``)
has no node-local file to write, so it gets no file-backed filter and the synonym feature
reports itself unavailable.

The file is provisioned by the backend at startup (``main.py``), the one process that mounts
it. A process without the mount (a Celery worker, a test runner) can still be the first to
create the chunk index, so a create OpenSearch rejects because this analyzer cannot be built
is retried :func:`without_synonym_analyzer`: the transcript index never fails over an optional
recall boost, and the admin API then reports the index as needing its rebuild.
"""

from __future__ import annotations

import copy
from typing import Any

from app.core.config import settings
from app.core.constants.search import SEARCH_SYNONYMS_FILE_NAME

SYNONYM_FILTER = "syn_graph"
SYNONYM_SEARCH_ANALYZER = "syn_search"
#: ``synonyms_path`` as the index settings state it: relative to the node's ``config`` dir.
SYNONYMS_ANALYSIS_PATH = f"analysis/{SEARCH_SYNONYMS_FILE_NAME}"


def synonyms_supported() -> bool:
    """Whether this deployment can place the rule file where OpenSearch reads it."""
    return settings.OPENSEARCH_AUTH != "sigv4"


def synonym_analysis() -> dict[str, dict[str, Any]]:
    """The ``settings.analysis`` entries of the synonym search analyzer (empty if unsupported)."""
    if not synonyms_supported():
        return {}
    return {
        "analyzer": {
            SYNONYM_SEARCH_ANALYZER: {
                "type": "custom",
                "tokenizer": "standard",
                "filter": ["lowercase", SYNONYM_FILTER],
            }
        },
        "filter": {
            SYNONYM_FILTER: {
                "type": "synonym_graph",
                "synonyms_path": SYNONYMS_ANALYSIS_PATH,
                "updateable": True,
                # A rule whose term the chain drops (a stop word) is skipped, not fatal: the
                # rules are admin text, and one bad rule must not stop a reload.
                "lenient": True,
            }
        },
    }


def content_syn_field() -> dict[str, Any]:
    """The ``content.syn`` multi-field: standard at index time, synonyms at search time."""
    field: dict[str, Any] = {"type": "text", "analyzer": "standard"}
    if synonyms_supported():
        field["search_analyzer"] = SYNONYM_SEARCH_ANALYZER
    return field


def is_synonym_build_failure(exc: Exception) -> bool:
    """Whether an index create failed only because this analyzer's resource is unreadable.

    OpenSearch answers ``400 illegal_argument_exception: Failed to build analyzers:
    [syn_search]`` when ``synonyms_path`` names a file the node cannot read.
    """
    # ``str`` carries the root cause's reason; ``info`` the whole response body.
    text = f"{exc} {getattr(exc, 'info', '')}"
    return "Failed to build analyzers" in text and f"[{SYNONYM_SEARCH_ANALYZER}]" in text


def without_synonym_analyzer(body: dict[str, Any]) -> dict[str, Any]:
    """A deep copy of an index ``body`` with the synonym analyzer, filter and binding removed.

    ``content.syn`` stays (standard analysis both ways), so a query naming it still runs.
    """
    stripped = copy.deepcopy(body)
    analysis = stripped.get("settings", {}).get("analysis", {})
    analysis.get("analyzer", {}).pop(SYNONYM_SEARCH_ANALYZER, None)
    analysis.get("filter", {}).pop(SYNONYM_FILTER, None)
    content = stripped.get("mappings", {}).get("properties", {}).get("content", {})
    syn = content.get("fields", {}).get("syn")
    if isinstance(syn, dict) and syn.get("search_analyzer") == SYNONYM_SEARCH_ANALYZER:
        del syn["search_analyzer"]
    return stripped
