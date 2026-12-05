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
"""

from __future__ import annotations

from typing import Any

from app.core.config import settings
from app.core.constants import SEARCH_SYNONYMS_FILE_NAME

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
