"""Tenant- and ACL-safe "did you mean" for the search page.

A phrase suggester over ``content.trigram`` with a ``direct_generator`` and ``collate``
(https://docs.opensearch.org/latest/search-plugins/searching-data/did-you-mean/ and the
suggesters reference, "Collate"). The suggester's term dictionary spans every tenant, so
collate is the leak guard, not an optimisation: each candidate is re-run as a query carrying the
caller's full scope filter and, with ``prune: false``, is dropped unless it matches a document
the caller can read. Without it "did you mean <a word only in another org's private meeting>"
is a data leak.

Accepted side channel (recorded in ``CLAUDE.md``): candidate scores use index-wide term
statistics, so other tenants can influence the ORDER among tenant-visible candidates, never
which terms are offered.
"""

import logging
from typing import Any

from opensearchpy.exceptions import OpenSearchException
from sqlalchemy.orm import Session

from app.core.constants.search import SEARCH_DIDYOUMEAN_MAX_QUERY_CHARS
from app.core.constants.search import SEARCH_DIDYOUMEAN_TIMEOUT_MS
from app.services.opensearch_service import client as _client
from app.services.search.search_infra import _chunks_index_verified
from app.services.search.space_routing import resolve
from app.services.search.suggestions import assistance_scope_filter

logger = logging.getLogger(__name__)

HIGHLIGHT_PRE_TAG = "<em>"
HIGHLIGHT_POST_TAG = "</em>"


def build_did_you_mean_body(query: str, scope_filter: list[dict[str, Any]]) -> dict[str, Any]:
    """The phrase-suggest request body; ``scope_filter`` is embedded in the collate query."""
    return {
        "size": 0,
        "timeout": f"{SEARCH_DIDYOUMEAN_TIMEOUT_MS}ms",
        "suggest": {
            "text": query,
            "did_you_mean": {
                "phrase": {
                    "field": "content.trigram",
                    "size": 1,
                    "gram_size": 3,
                    "direct_generator": [
                        {
                            "field": "content.trigram",
                            "suggest_mode": "missing",
                            "min_word_length": 3,
                        }
                    ],
                    "highlight": {"pre_tag": HIGHLIGHT_PRE_TAG, "post_tag": HIGHLIGHT_POST_TAG},
                    "collate": {
                        "query": {
                            "source": {
                                "bool": {
                                    "must": [{"match": {"content": {"query": "{{suggestion}}"}}}],
                                    "filter": scope_filter,
                                }
                            }
                        },
                        "prune": False,
                    },
                }
            },
        },
    }


def get_did_you_mean(
    query: str,
    user_id: int,
    organization_id: int | None = None,
    include_quarantined: bool = False,
    exclude_file_uuids: list[str] | None = None,
    db: Session | None = None,
) -> dict[str, str] | None:
    """Return a spelling correction the caller could actually find, or None.

    Args:
        query: The search text; longer than ``SEARCH_DIDYOUMEAN_MAX_QUERY_CHARS`` is cut.
        user_id: Current user ID.
        organization_id: Active org id (None = personal) - tenant gate.
        include_quarantined: The quarantine review exemption.
        exclude_file_uuids: The caller's hidden files.
        db: The request's session, for the readable-collection lookup of the scope filter.

    Returns:
        ``{"text": ..., "highlighted": ...}``, or None when there is no safe suggestion or the
        cluster is unavailable (a correction is optional; the results page does not depend on it).
    """
    query = query.strip()[:SEARCH_DIDYOUMEAN_MAX_QUERY_CHARS]
    if not query or not _client.opensearch_client:
        return None

    index_name = resolve(organization_id).read_alias
    if not _chunks_index_verified(_client.opensearch_client, index_name):
        return None

    scope_filter = assistance_scope_filter(
        user_id,
        organization_id,
        include_quarantined=include_quarantined,
        exclude_file_uuids=exclude_file_uuids,
        db=db,
    )
    try:
        response = _client.opensearch_client.search(
            index=index_name, body=build_did_you_mean_body(query, scope_filter)
        )
    except OpenSearchException as e:
        logger.warning("did-you-mean unavailable: %s", e)
        return None

    for entry in response.get("suggest", {}).get("did_you_mean", []):
        for option in entry.get("options", []):
            text = option.get("text")
            if text and text.lower() != query.lower():
                return {"text": text, "highlighted": option.get("highlighted", text)}
    return None
