"""The ``chunk_derived_fields_v1`` ingest pipeline: derived chunk fields, one implementation.

Every versioned chunk index sets it as ``index.final_pipeline``
(https://docs.opensearch.org/latest/install-and-configure/configuring-opensearch/index-settings/).
A final pipeline runs after any default or request pipeline, so it follows the ML Commons
embedding pipeline under the ``opensearch`` provider, and it applies to documents moved by
``_reindex`` as well (https://docs.opensearch.org/latest/api-reference/document-apis/reindex/;
the integration test ``test_derived_fields_opensearch.py`` proves it on the pinned 3.10.1). So
ordinary writes and the copy-mode backfill share one script, with no Python copy of the rule.

The pipeline must exist before any index that names it is written to; ``ensure_derived_fields_
pipeline`` is called by every index creation and by the boot-time ensure, and heals drift.
"""

from __future__ import annotations

import logging
from functools import cache
from pathlib import Path
from typing import Any

from opensearchpy.exceptions import NotFoundError

from app.services.opensearch_service import client as _client
from app.services.opensearch_service.client import OpenSearchUnavailableError
from app.services.search.embedding_space import DEFAULT_EMBEDDING_SPACE
from app.services.search.language_fields import SEARCH_LANGUAGE_FIELDS

logger = logging.getLogger(__name__)

DERIVED_FIELDS_PIPELINE_ID = "chunk_derived_fields_v1"

_SCRIPT_PATH = Path(__file__).with_name("derived_fields.painless")


@cache
def _script_source() -> str:
    return _SCRIPT_PATH.read_text(encoding="utf-8")


def derived_fields_pipeline_body() -> dict[str, Any]:
    """The pipeline body: a single ``script`` processor. The drift check reads it too."""
    return {
        "description": "Derived chunk fields: content_<lang> and the embedding_space backfill",
        "processors": [
            {
                "script": {
                    "lang": "painless",
                    "source": _script_source(),
                    "params": {
                        "languages": list(SEARCH_LANGUAGE_FIELDS),
                        "default_space": DEFAULT_EMBEDDING_SPACE,
                    },
                }
            }
        ],
    }


def pipeline_matches(live: dict[str, Any], expected: dict[str, Any]) -> bool:
    """Whether a pipeline as OpenSearch echoes it is the expected one (pure).

    Compares the processor list exactly: the shape, then the script's language, source and
    params. ``description`` is not compared; it is documentation.
    """
    live_processors = live.get("processors") or []
    wanted = expected["processors"]
    if len(live_processors) != len(wanted):
        return False
    for got, want in zip(live_processors, wanted, strict=True):
        if set(got) != {"script"}:
            return False
        keys = ("lang", "source", "params")
        if any(got["script"].get(key) != want["script"].get(key) for key in keys):
            return False
    return True


def ensure_derived_fields_pipeline() -> None:
    """Create the pipeline, or replace it when it has drifted.

    Raises:
        OpenSearchUnavailableError: no client.
        OpenSearchException: the cluster call failed. An index that names a missing pipeline
            rejects every write, so callers must not continue past a failure.
    """
    client = _client.opensearch_client
    if client is None:
        raise OpenSearchUnavailableError("OpenSearch client unavailable")
    expected = derived_fields_pipeline_body()
    try:
        response = client.ingest.get_pipeline(id=DERIVED_FIELDS_PIPELINE_ID)
        if pipeline_matches(response.get(DERIVED_FIELDS_PIPELINE_ID, {}), expected):
            return
        logger.info("Ingest pipeline %s drifted, recreating", DERIVED_FIELDS_PIPELINE_ID)
    except NotFoundError:
        logger.info("Ingest pipeline %s not found, creating it", DERIVED_FIELDS_PIPELINE_ID)
    client.ingest.put_pipeline(id=DERIVED_FIELDS_PIPELINE_ID, body=expected)
