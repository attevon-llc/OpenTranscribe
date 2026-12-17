"""An OpenSearch outage must stop the label drift scan, not read as "no drift" (audit D3).

``indexed_speaker_labels`` used to swallow every error and return ``{}``; ``detect_label_drift``
then advanced and stored its cursor and reported a clean scan. Only a missing chunk alias means
"no chunks"; anything else has to reach the maintenance task's own handler.
"""

from __future__ import annotations

import pytest
from opensearchpy.exceptions import ConnectionError as OpenSearchConnectionError
from opensearchpy.exceptions import NotFoundError

from app.services import opensearch_service
from app.services.privacy import label_reindex


class _Client:
    def __init__(self, error: Exception) -> None:
        self._error = error

    def search(self, **_: object) -> dict:
        raise self._error


def test_an_unreachable_index_raises_instead_of_reporting_no_labels(monkeypatch):
    monkeypatch.setattr(
        opensearch_service,
        "opensearch_client",
        _Client(OpenSearchConnectionError("N/A", "connection refused", Exception("down"))),
    )

    with pytest.raises(OpenSearchConnectionError):
        label_reindex.indexed_speaker_labels(["a-uuid"])


def test_a_missing_chunk_alias_means_no_chunks(monkeypatch):
    monkeypatch.setattr(
        opensearch_service,
        "opensearch_client",
        _Client(NotFoundError(404, "index_not_found_exception", {})),
    )

    assert label_reindex.indexed_speaker_labels(["a-uuid"]) == {}


def test_no_client_is_an_outage_not_an_empty_index(monkeypatch):
    monkeypatch.setattr(opensearch_service, "opensearch_client", None)

    with pytest.raises(RuntimeError):
        label_reindex.indexed_speaker_labels(["a-uuid"])
