"""Index-level speed arms applied to every live chunk index at bootstrap (#1076 SQ-P, 9.2).

Two dynamic settings, each an env-only measurement knob. Unset (the default) leaves the index as
it is and reads nothing; ``true`` or ``false`` makes every live index match, so an arm can be
switched on and back off. An index is only written when it differs:

* ``SEARCH_EAGER_GLOBAL_ORDINALS`` -> ``eager_global_ordinals`` on the ``language`` and
  ``content_type`` keyword fields. Global ordinals are then built at refresh instead of by the
  first terms aggregation after it (the facets); refresh gets slower and uses heap. The
  parameter is updatable on an existing field, so the field's own mapping is read and written
  back with only that parameter changed.
* ``SEARCH_HYBRID_DISTINCT_GROUPS`` -> ``index.neural_search.hybrid_collapse_distinct_groups_enabled``
  (OpenSearch 3.10): a collapsed hybrid query returns up to ``size`` distinct files instead of
  deduplicating the top ``size`` chunks, so the fused window holds more files. It is read on
  every request; changing it between two pages of one list makes those pages inconsistent, which
  is why it is applied at bootstrap only.

Best-effort: a cluster that refuses a setting (an older OpenSearch without the 3.10 one) logs a
warning and keeps searching with the index as it is.

Docs: https://docs.opensearch.org/latest/mappings/mapping-parameters/eager_global_ordinals/ ;
https://docs.opensearch.org/latest/vector-search/ai-search/hybrid-search/collapse/ ("Returning
distinct groups").
"""

from __future__ import annotations

import logging
from typing import Any

from opensearchpy.exceptions import OpenSearchException

from app.core.config import settings

logger = logging.getLogger(__name__)

#: Keyword fields the facets aggregate on with ``terms``.
EAGER_ORDINAL_FIELDS = ("language", "content_type")
DISTINCT_GROUPS_SETTING = "index.neural_search.hybrid_collapse_distinct_groups_enabled"


def apply_index_tuning(client: Any, index: str) -> None:
    """Bring ``index`` (a concrete chunk index) in line with the index-level knobs that are set."""
    eager = settings.SEARCH_EAGER_GLOBAL_ORDINALS
    if eager is not None:
        try:
            _tune_ordinals(client, index, eager)
        except OpenSearchException as exc:
            logger.warning("eager_global_ordinals not applied to %s: %s", index, exc)
    distinct = settings.SEARCH_HYBRID_DISTINCT_GROUPS
    if distinct is not None:
        try:
            _tune_distinct_groups(client, index, distinct)
        except OpenSearchException as exc:
            logger.warning("%s not applied to %s: %s", DISTINCT_GROUPS_SETTING, index, exc)


def _tune_ordinals(client: Any, index: str, eager: bool) -> None:
    mapping: dict[str, Any] = client.indices.get_mapping(index=index)
    first: dict[str, Any] = next(iter(mapping.values()), {})
    properties: dict[str, Any] = first.get("mappings", {}).get("properties", {})
    changes = {
        field: {**properties[field], "eager_global_ordinals": eager}
        for field in EAGER_ORDINAL_FIELDS
        if field in properties
        and bool(properties[field].get("eager_global_ordinals", False)) != eager
    }
    if changes:
        client.indices.put_mapping(index=index, body={"properties": changes})
        logger.info("eager_global_ordinals=%s on %s of %s", eager, sorted(changes), index)


def _tune_distinct_groups(client: Any, index: str, enabled: bool) -> None:
    current: dict[str, Any] = client.indices.get_settings(
        index=index, params={"flat_settings": "true"}
    )
    first: dict[str, Any] = next(iter(current.values()), {})
    flat: dict[str, Any] = first.get("settings", {})
    value = str(flat.get(DISTINCT_GROUPS_SETTING, "false")).lower() == "true"
    if value != enabled:
        client.indices.put_settings(index=index, body={DISTINCT_GROUPS_SETTING: enabled})
        logger.info("%s=%s on %s", DISTINCT_GROUPS_SETTING, enabled, index)
