"""Vectors of one embedding model only: the guard every speaker-index write passes.

``speakers_v5`` records the model its vectors come from in ``_meta.model_revision`` (plan Wave E
§1.1). A writer that knows which model produced its vector passes that revision; a vector from
any other model (a stray legacy producer, such as the in-process WeSpeaker fallback before the
engine diarizer replaces it) is refused, so two embedding spaces never share the index and every
cosine stays meaningful.

* The refusal is a return value and an ERROR log line, never an exception: a write refused
  here must not fail the request or the task around it.
* ``None`` means the caller derived the vector from vectors already in the index (a profile or
  cluster average, a merge): there is no separate producer to check.
* The expected revision is read from the index's ``_meta`` and cached for ``CACHE_TTL_S``; when
  ``_meta`` names none yet, the code's pin (``embedding_models.SPEAKER_EMBEDDING_MODEL``) is
  the expected revision. When neither names one, nothing that declares a producer is written
  (fail closed).
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any
from typing import Final

from opensearchpy.exceptions import NotFoundError

from app.core import embedding_models
from app.core.embedding_models import get_speaker_index_v5
from app.services.opensearch_service import client as _client
from app.services.opensearch_service.client import CLUSTER_UNAVAILABLE_ERRORS

logger = logging.getLogger(__name__)

#: How long one read of ``speakers_v5`` ``_meta`` is trusted.
CACHE_TTL_S: Final = 60.0

_cache: tuple[float, str | None] | None = None
_lock = threading.Lock()


def _read_revision() -> str | None:
    """``_meta.model_revision`` of ``speakers_v5``, else the code's pin."""
    pin = embedding_models.SPEAKER_EMBEDDING_MODEL.model_revision
    client = _client.opensearch_client
    if client is None:
        return pin
    index = get_speaker_index_v5()
    try:
        mapping = client.indices.get_mapping(index=index)
    except NotFoundError:
        return pin  # not created yet: the pin is what it will record
    except CLUSTER_UNAVAILABLE_ERRORS:
        logger.warning("Could not read %s _meta; using the pinned model revision", index)
        return pin
    first: dict[str, Any] = next(iter(mapping.values()), {})
    meta = first.get("mappings", {}).get("_meta", {}) or {}
    return str(meta["model_revision"]) if meta.get("model_revision") else pin


def expected_revision() -> str | None:
    """The model revision every declared speaker vector must carry (cached ``CACHE_TTL_S``)."""
    global _cache
    now = time.monotonic()
    with _lock:
        if _cache is not None and now - _cache[0] < CACHE_TTL_S:
            return _cache[1]
    revision = _read_revision()
    with _lock:
        _cache = (now, revision)
    return revision


def refuses(model_revision: str | None, *, what: str) -> bool:
    """Whether a write of vectors from ``model_revision`` must be refused (logged at ERROR).

    Args:
        model_revision: The producing model's revision; ``None`` for a vector derived from
            vectors already in the index.
        what: What is being written, for the log line (never a name or a path).
    """
    if model_revision is None:
        return False
    expected = expected_revision()
    if expected is not None and model_revision == expected:
        return False
    logger.error(
        "Refused to write %s: produced by model %r, but speakers_v5 holds %r",
        what,
        model_revision,
        expected,
    )
    return True
