"""Chunk indexing never writes when the chunk plane could not be ensured.

``ensure_chunks_index_exists`` returns False when it cannot create the plane, and the indexing
service ignored that and bulk-wrote to the ``transcript_chunks`` write alias anyway. With no
alias, OpenSearch's ``action.auto_create_index`` (on by default) made a CONCRETE index of that
name with dynamic mapping, every string a ``text`` field. Measured on the wave-2 fresh stack:
that index was then migrated into ``transcript_chunks_v6_0001``, every later terms aggregation
or sort on ``file_uuid`` / ``doc_type`` failed with "Text fields are not optimised for
operations that require per-document field data", and alias lookups answered "no such index".
One failed create became a permanently mis-mapped plane. Failing the task instead is safe:
document ids are deterministic, so the retry overwrites.
"""

from __future__ import annotations

import pytest


def test_a_plane_that_could_not_be_ensured_fails_the_index_and_writes_nothing(monkeypatch):
    from app.services.search import indexing_service

    writes: list[int] = []
    for name, value in (
        ("is_neural_pipeline_available", lambda: True),
        ("ensure_chunks_index_exists", lambda: False),
        ("ensure_search_pipeline_exists", lambda: True),
        ("get_opensearch_client", lambda: object()),
    ):
        monkeypatch.setattr(indexing_service, name, value)
    service = indexing_service.TranscriptIndexingService

    def _record_write(self, chunks, use_neural_pipeline):
        writes.append(len(chunks))
        return len(chunks)

    monkeypatch.setattr(service, "_bulk_index_chunks", _record_write)

    with pytest.raises(RuntimeError, match="chunk index"):
        service().index_transcript_chunks(
            file_id=1,
            file_uuid="33333333-3333-4333-8333-333333333333",
            user_id=1,
            segments=[{"start": 0.0, "end": 4.0, "text": "a sentence", "speaker": "SPEAKER_00"}],
            title="A recording",
            speakers=["SPEAKER_00"],
            tags=[],
        )

    assert writes == []
