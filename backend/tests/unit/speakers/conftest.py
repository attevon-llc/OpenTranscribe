"""Shared fake for the speaker cosine-space tests (issues #674, #690)."""

import pytest


class FakeCosinesimilIndex:
    """Stands in for an OpenSearch index mapped ``"space_type": "cosinesimil"``.

    Scores documents the way OpenSearch does — ``(1 + cosine) / 2`` — and applies
    ``min_score`` in that same space, so what the tests measure is the gate the
    real server would apply. The arithmetic is spelled out here rather than taken
    from :mod:`app.utils.cosine_space` on purpose: a fake that shares the function
    under test cannot disagree with it.
    """

    def __init__(self, raw_cosines: list[float]) -> None:
        self._raw_cosines = list(raw_cosines)
        self.last_body: dict | None = None

    def search(self, index: str, body: dict) -> dict:
        self.last_body = body
        min_score = body.get("min_score")
        hits = []
        for speaker_id, raw_cosine in enumerate(self._raw_cosines, start=1):
            score = (1.0 + raw_cosine) / 2.0
            if min_score is not None and score < min_score:
                continue
            hits.append({"_score": score, "_source": {"speaker_id": speaker_id}})
        return {"hits": {"hits": hits}}


@pytest.fixture
def fake_index(monkeypatch):
    """Install a fake cosinesimil index and hand the factory back to the test."""
    from app.services import opensearch_service

    def _install(raw_cosines: list[float]) -> FakeCosinesimilIndex:
        index = FakeCosinesimilIndex(raw_cosines)
        monkeypatch.setattr(opensearch_service, "opensearch_client", index)
        return index

    return _install
